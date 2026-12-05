"""
JSON API for replies to disciplinary (corrective) actions.

An employee named on an action writes one reply to it, optionally with an
attachment. HR, holding change_disciplinaryaction, records the outcome:
upheld, reduced or withdrawn, with a note. The employee can change the reply
until an outcome is recorded. HR can also enter a reply on someone's behalf,
for one handed in on paper.
"""

import logging

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from notifications.signals import notify
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from horilla_auth.models import HorillaUser
from employee.models import DisciplinaryAction, DisciplinaryActionResponse, Employee
from horilla_api.api_methods.base.pagination import HorillaPageNumberPagination

DECIDE_PERM = "employee.change_disciplinaryaction"
VIEW_PERM = "employee.view_disciplinaryaction"

logger = logging.getLogger(__name__)


def _name(employee):
    return employee.get_full_name() if employee else None


class DisciplinaryActionResponseSerializer(serializers.ModelSerializer):
    action_title = serializers.CharField(source="action.action.title", read_only=True)
    respond_by = serializers.DateField(source="action.respond_by", read_only=True)
    employee_name = serializers.SerializerMethodField()
    outcome_display = serializers.CharField(
        source="get_outcome_display", read_only=True
    )
    decided_by_name = serializers.SerializerMethodField()
    late = serializers.BooleanField(source="is_late", read_only=True)

    class Meta:
        model = DisciplinaryActionResponse
        fields = (
            "id",
            "action",
            "action_title",
            "respond_by",
            "employee",
            "employee_name",
            "reply",
            "attachment",
            "submitted_at",
            "late",
            "outcome",
            "outcome_display",
            "outcome_note",
            "decided_by",
            "decided_by_name",
            "decided_at",
        )
        read_only_fields = (
            "id",
            "submitted_at",
            "decided_by",
            "decided_at",
        )

    def get_employee_name(self, obj):
        return _name(obj.employee)

    def get_decided_by_name(self, obj):
        return _name(obj.decided_by)


class ReplySerializer(serializers.Serializer):
    reply = serializers.CharField(trim_whitespace=True)
    attachment = serializers.FileField(required=False, allow_null=True)


class OutcomeSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(
        choices=DisciplinaryActionResponse.OUTCOME_CHOICES
    )
    outcome_note = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=True
    )


def _forbidden(detail=None):
    return Response(
        {"detail": detail or _("You do not have permission to perform this action.")},
        status=status.HTTP_403_FORBIDDEN,
    )


def _not_found(detail):
    return Response({"detail": detail}, status=status.HTTP_404_NOT_FOUND)


def _caller(request):
    return getattr(request.user, "employee_get", None)


def _visible_responses(request):
    queryset = DisciplinaryActionResponse.objects.select_related(
        "action__action", "employee", "decided_by"
    )
    if request.user.has_perm(VIEW_PERM):
        return queryset
    caller = _caller(request)
    if caller is None:
        return queryset.none()
    ids = [caller.pk, *caller.get_subordinate_employees().values_list("pk", flat=True)]
    return queryset.filter(employee_id__in=ids)


def _deciders(company_id):
    """
    Active users who may record an outcome on a reply from someone in this
    company: superusers, holders of the permission itself, and members of
    a group that grants it -- for this company, when group grants are made
    per company.
    """
    app_label, codename = DECIDE_PERM.split(".")
    permission = Permission.objects.filter(
        content_type__app_label=app_label, codename=codename
    ).first()
    who = Q(is_superuser=True)
    if permission is not None:
        who |= Q(user_permissions=permission)
        if getattr(settings, "COMPANY_SCOPED_PERMISSIONS", False):
            grants = Q(company_group_assignments__group__permissions=permission)
            if company_id is not None:
                grants &= Q(company_group_assignments__company_id=company_id)
            who |= grants
        else:
            who |= Q(groups__permissions=permission)
    return HorillaUser.objects.filter(who, is_active=True).distinct()


def _tell_deciders(request, response, changed=False):
    """Let HR know a reply is in, or has changed, so they can decide on it."""
    try:
        work_info = getattr(response.employee, "employee_work_info", None)
        company_id = getattr(work_info, "company_id_id", None)
        recipients = _deciders(company_id).exclude(pk=request.user.pk)
        if not recipients.exists():
            return
        if changed:
            verb = gettext_noop("%(employee)s changed their reply to %(action)s.")
        elif response.is_late:
            verb = gettext_noop("%(employee)s replied late to %(action)s.")
        else:
            verb = gettext_noop("%(employee)s replied to %(action)s.")
        notify.send(
            response.employee,
            recipient=recipients,
            verb=verb,
            verb_params={
                "employee": response.employee.get_full_name(),
                "action": str(response.action.action),
            },
            redirect=reverse("disciplinary-actions"),
            icon="chatbox-ellipses",
            api_redirect=f"/api/v1/employee/disciplinary-action/{response.action_id}/",
        )
    except Exception:
        # The reply is saved either way; a failed notice must not undo it.
        logger.exception("Could not notify HR of disciplinary reply %s", response.pk)


OUTCOME_VERBS = {
    DisciplinaryActionResponse.OUTCOME_PENDING: gettext_noop(
        "Your reply to %(action)s was reopened. You can change it."
    ),
    DisciplinaryActionResponse.OUTCOME_UPHELD: gettext_noop(
        "%(action)s was upheld after your reply."
    ),
    DisciplinaryActionResponse.OUTCOME_REDUCED: gettext_noop(
        "%(action)s was reduced after your reply."
    ),
    DisciplinaryActionResponse.OUTCOME_WITHDRAWN: gettext_noop(
        "%(action)s was withdrawn after your reply."
    ),
}


def _tell_employee(request, response):
    """Let the employee know what HR decided on their reply."""
    try:
        user = response.employee.employee_user_id
        verb = OUTCOME_VERBS.get(response.outcome)
        if user is None or not user.is_active or user.pk == request.user.pk or not verb:
            return
        notify.send(
            _caller(request) or response.employee,
            recipient=user,
            verb=verb,
            verb_params={"action": str(response.action.action)},
            # HR's note, which the employee reads with the outcome.
            description=response.outcome_note or None,
            redirect=reverse("disciplinary-actions"),
            icon="chatbox-ellipses",
            api_redirect=f"/api/v1/employee/disciplinary-action/{response.action_id}/",
        )
    except Exception:
        # The outcome is saved either way; a failed notice must not undo it.
        logger.exception("Could not notify employee of outcome on reply %s", response.pk)


def _is_named(action, employee):
    return action.employee_id.filter(pk=employee.pk).exists()


class DisciplinaryActionResponseAPIView(APIView):
    """
    GET    disciplinary-action-response/            replies you can see; filter
                                                    by ?action= and ?employee=
    POST   disciplinary-action-response/            reply to an action
    GET    disciplinary-action-response/<pk>/       one reply
    PATCH  disciplinary-action-response/<pk>/       change the reply before
                                                    an outcome is recorded
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        queryset = _visible_responses(request)
        if pk is not None:
            response = queryset.filter(pk=pk).first()
            if response is None:
                return _not_found(_("Reply not found."))
            return Response(DisciplinaryActionResponseSerializer(response).data)
        for key in ("action", "employee", "outcome"):
            value = request.GET.get(key)
            if value not in (None, ""):
                queryset = queryset.filter(**{key: value})
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(queryset, request)
        return paginator.get_paginated_response(
            DisciplinaryActionResponseSerializer(page, many=True).data
        )

    def post(self, request, pk=None):
        if pk is not None:
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)
        caller = _caller(request)
        action = DisciplinaryAction.objects.filter(pk=request.data.get("action")).first()
        if action is None:
            return Response(
                {"action": [_("Choose the action you are replying to.")]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        employee_id = request.data.get("employee")
        if employee_id in (None, ""):
            employee = caller
        else:
            employee = Employee.objects.filter(pk=employee_id).first()
        if employee is None:
            return Response(
                {"employee": [_("Choose whose reply this is.")]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Your own reply, or HR entering one handed in on paper.
        if (caller is None or employee.pk != caller.pk) and not request.user.has_perm(
            DECIDE_PERM
        ):
            return _forbidden()
        if not _is_named(action, employee):
            return Response(
                {"action": [_("This action is not against this employee.")]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if DisciplinaryActionResponse.objects.filter(
            action=action, employee=employee
        ).exists():
            return Response(
                {"detail": _("A reply to this action is already in. Change that one instead.")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ReplySerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        response = DisciplinaryActionResponse.objects.create(
            action=action,
            employee=employee,
            reply=serializer.validated_data["reply"],
            attachment=serializer.validated_data.get("attachment"),
            submitted_at=timezone.now(),
        )
        _tell_deciders(request, response)
        return Response(
            DisciplinaryActionResponseSerializer(response).data,
            status=status.HTTP_201_CREATED,
        )

    def patch(self, request, pk=None):
        if pk is None:
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)
        response = _visible_responses(request).filter(pk=pk).first()
        if response is None:
            return _not_found(_("Reply not found."))
        caller = _caller(request)
        is_own = caller is not None and caller.pk == response.employee_id
        if not is_own and not request.user.has_perm(DECIDE_PERM):
            return _forbidden()
        if response.outcome != DisciplinaryActionResponse.OUTCOME_PENDING:
            return Response(
                {"detail": _("An outcome is recorded on this reply, so it can no longer change.")},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = ReplySerializer(data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        data = serializer.validated_data
        if "reply" in data:
            response.reply = data["reply"]
        if "attachment" in data:
            response.attachment = data["attachment"]
        response.save()
        _tell_deciders(request, response, changed=True)
        return Response(DisciplinaryActionResponseSerializer(response).data)


class DisciplinaryActionResponseOutcomeAPIView(APIView):
    """
    POST disciplinary-action-response/<pk>/outcome/
        {"outcome": "upheld" | "reduced" | "withdrawn" | "pending", "outcome_note": "..."}

    Records HR's decision on a reply. Setting it back to pending reopens the
    reply for the employee to change.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not request.user.has_perm(DECIDE_PERM):
            return _forbidden()
        response = DisciplinaryActionResponse.objects.filter(pk=pk).first()
        if response is None:
            return _not_found(_("Reply not found."))
        caller = _caller(request)
        if caller is not None and caller.pk == response.employee_id:
            return _forbidden(_("Someone else must decide on your own reply."))
        serializer = OutcomeSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        outcome = serializer.validated_data["outcome"]
        note = serializer.validated_data.get("outcome_note", "")
        if outcome == DisciplinaryActionResponse.OUTCOME_REDUCED and not note:
            return Response(
                {"outcome_note": [_("Say what the action is reduced to.")]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        response.outcome = outcome
        response.outcome_note = note
        if outcome == DisciplinaryActionResponse.OUTCOME_PENDING:
            response.decided_by = None
            response.decided_at = None
        else:
            response.decided_by = _caller(request)
            response.decided_at = timezone.now()
        response.save()
        _tell_employee(request, response)
        return Response(DisciplinaryActionResponseSerializer(response).data)
