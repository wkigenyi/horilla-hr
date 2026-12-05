"""
POST disciplinary-action/<pk>/lift/

Ends a suspension in days before its time, or one that runs until further
notice. The action keeps its record and gains the day it was lifted; the
employees named on it can sign in again straight away, unless another action
still keeps them out.
"""

from datetime import date, timedelta

from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from employee.models import DisciplinaryAction
from horilla_api.api_serializers.employee.serializers import (
    DisciplinaryActionSerializer,
)
from horilla_auth.models import HorillaUser

LIFT_PERM = "employee.change_disciplinaryaction"


def running_suspension(action, day):
    """A suspension in days that has started, is not lifted and has not run out."""
    if action.action.action_type != "suspension" or action.unit_in == "hours":
        return False
    if action.start_date is None or action.start_date > day or action.lifted_on:
        return False
    return not action.days or action.start_date + timedelta(days=action.days) > day


def _still_kept_out(employee, lifted, day):
    """Whether another sign-in-blocking action still applies to the employee."""
    others = (
        DisciplinaryAction.objects.filter(employee_id=employee, action__block_option=True)
        .exclude(pk=lifted.pk)
        .select_related("action")
    )
    for other in others:
        kind = other.action.action_type
        if kind == "dismissal" and other.start_date and other.start_date <= day:
            return True
        if running_suspension(other, day):
            return True
    return False


class LiftSuspensionAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not request.user.has_perm(LIFT_PERM):
            return Response(
                {"detail": _("You do not have permission to perform this action.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        action = (
            DisciplinaryAction.objects.select_related("action").filter(pk=pk).first()
        )
        if action is None:
            return Response(
                {"detail": _("Action not found.")}, status=status.HTTP_404_NOT_FOUND
            )
        caller = getattr(request.user, "employee_get", None)
        if caller is not None and action.employee_id.filter(pk=caller.pk).exists():
            return Response(
                {"detail": _("Someone else must lift your own suspension.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        today = date.today()
        if not running_suspension(action, today):
            return Response(
                {"detail": _("Only a suspension in days that is running can be lifted.")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            action.lifted_on = today
            action.save(update_fields=["lifted_on"])
            if action.action.block_option:
                free = [
                    employee.employee_user_id_id
                    for employee in action.employee_id.exclude(
                        employee_user_id__isnull=True
                    )
                    if not _still_kept_out(employee, action, today)
                ]
                HorillaUser.objects.filter(id__in=free).update(is_active=True)
        return Response(DisciplinaryActionSerializer(action).data)
