from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from base.auth_backends import company_scoped_active, get_allowed_company_ids
from base.models import Company, Department, EmployeeType, JobPosition
from employee.models import (
    Actiontype,
    DisciplinaryAction,
    Employee,
    EmployeeBankDetails,
    EmployeeWorkInformation,
    Policy,
)
from horilla_documents.models import Document, DocumentRequest

from ...api_methods.employee.methods import get_next_badge_id


class ActiontypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Actiontype
        fields = ["id", "title", "action_type", "block_option"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        kind = attrs.get("action_type") or getattr(self.instance, "action_type", None)
        # A warning or corrective action never blocks sign-in; the web form
        # clears it the same way.
        if kind in Actiontype.NON_BLOCKING:
            attrs["block_option"] = False
        return attrs


class EmployeeListSerializer(serializers.ModelSerializer):
    """
    Directory row. Matches the columns on the web employee table.

    Personal email stays, as it already did. Phone is included only for a
    caller who holds ``employee.view_employee``, the same gate the web table
    uses for the phone column. Salary, address and bank details stay off this
    payload; the work-info and bank ids are pointers, not the records.
    """

    job_position_name = serializers.CharField(
        source="employee_work_info.job_position_id.job_position", read_only=True
    )
    department_name = serializers.CharField(
        source="employee_work_info.department_id.department", read_only=True
    )
    shift_name = serializers.CharField(
        source="employee_work_info.shift_id.employee_shift", read_only=True
    )
    work_type_name = serializers.CharField(
        source="employee_work_info.work_type_id.work_type", read_only=True
    )
    job_role_name = serializers.CharField(
        source="employee_work_info.job_role_id.job_role", read_only=True
    )
    reporting_manager = serializers.CharField(
        source="employee_work_info.reporting_manager_id", read_only=True
    )
    company_name = serializers.CharField(
        source="employee_work_info.company_id.company", read_only=True
    )
    work_email = serializers.CharField(
        source="employee_work_info.email", read_only=True
    )
    date_joining = serializers.DateField(
        source="employee_work_info.date_joining", read_only=True
    )
    employee_work_info_id = serializers.CharField(
        source="employee_work_info.id", read_only=True
    )
    employee_bank_details_id = serializers.CharField(
        source="employee_bank_details.id", read_only=True
    )
    # The list includes archived people (an archived employee can still be
    # someone's reporting manager), so each row says which it is.
    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = Employee
        fields = [
            "id",
            "employee_first_name",
            "employee_last_name",
            "email",
            "phone",
            "badge_id",
            "employee_profile",
            "job_position_name",
            "department_name",
            "shift_name",
            "work_type_name",
            "job_role_name",
            "reporting_manager",
            "company_name",
            "work_email",
            "date_joining",
            "employee_work_info_id",
            "employee_bank_details_id",
            "is_active",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.has_perm("employee.view_employee"):
            data.pop("phone", None)
        return data


class EmployeeSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(
        source="employee_work_info.department_id.department", read_only=True
    )
    department_id = serializers.CharField(
        source="employee_work_info.department_id.id", read_only=True
    )
    job_position_name = serializers.CharField(
        source="employee_work_info.job_position_id.job_position", read_only=True
    )
    job_position_id = serializers.CharField(
        source="employee_work_info.job_position_id.id", read_only=True
    )
    employee_work_info_id = serializers.CharField(
        source="employee_work_info.id", read_only=True
    )
    employee_bank_details_id = serializers.CharField(
        source="employee_bank_details.id", read_only=True
    )

    class Meta:
        model = Employee
        fields = "__all__"
        read_only_fields = ("employee_user_id",)

    def create(self, validated_data):
        validated_data["badge_id"] = get_next_badge_id()
        return super().create(validated_data)


class EmployeeCreateSerializer(EmployeeSerializer):
    """
    A new employee, with the company and joining date they cannot be added without.

    Both live on the work information, so they are written there in the same
    transaction. ``create_contract`` (on unless turned off) gives the employee a
    draft contract starting on the joining date; payroll uses it once someone
    confirms the pay and activates it.
    """

    company_id = serializers.PrimaryKeyRelatedField(
        queryset=Company.objects.all(),
        write_only=True,
        error_messages={"required": _("Choose a company."), "null": _("Choose a company.")},
    )
    date_joining = serializers.DateField(
        write_only=True,
        error_messages={
            "required": _("Enter the joining date."),
            "null": _("Enter the joining date."),
        },
    )
    create_contract = serializers.BooleanField(write_only=True, default=True)

    def validate_company_id(self, company):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if (
            user is not None
            and company_scoped_active()
            and not user.is_superuser
            and company.pk not in set(get_allowed_company_ids(user) or [])
        ):
            raise serializers.ValidationError(_("You cannot add people to that company."))
        return company

    def create(self, validated_data):
        company = validated_data.pop("company_id")
        joined = validated_data.pop("date_joining")
        with_contract = validated_data.pop("create_contract", True)
        with transaction.atomic():
            employee = super().create(validated_data)
            work_info, _created = EmployeeWorkInformation.objects.get_or_create(
                employee_id=employee
            )
            work_info.company_id = company
            work_info.date_joining = joined
            work_info.skip_draft_contract = not with_contract
            work_info.save()
        return employee


class EmployeeSelfSerializer(serializers.ModelSerializer):
    """
    The fields a person may change on their own record.

    ``EmployeeSerializer`` is ``fields = "__all__"``, which is right for an HR
    user editing anyone and wrong for everyone else: routed through it, an
    employee updating their own profile could also set ``is_active``,
    ``badge_id`` or ``additional_info``, and rename themselves.

    This is an allowlist rather than an exclude list on purpose -- a field
    added to Employee later is then non-editable by default, which is the
    direction an accident should fail in.

    Deliberately absent, and HR-owned: ``email`` (unique, and what
    notifications key off), ``employee_first_name``/``employee_last_name``
    (identity), ``national_id``, ``tax_id``, ``nssf_id``, ``badge_id``,
    ``is_active``, ``additional_info``, and the onboarding provenance flags.
    """

    class Meta:
        model = Employee
        fields = (
            "employee_profile",
            "phone",
            "address",
            "country",
            "state",
            "city",
            "zip",
            "dob",
            "gender",
            "qualification",
            "experience",
            "marital_status",
            "children",
            "emergency_contact",
            "emergency_contact_name",
            "emergency_contact_relation",
        )


class EmployeeWorkInformationSerializer(serializers.ModelSerializer):
    job_position_name = serializers.CharField(
        source="job_position_id.job_position", read_only=True
    )
    department_name = serializers.CharField(
        source="department_id.department", read_only=True
    )
    shift_name = serializers.CharField(source="shift_id.employee_shift", read_only=True)
    employee_type_name = serializers.CharField(
        source="employee_type_id.employee_type", read_only=True
    )
    reporting_manager_first_name = serializers.CharField(
        source="reporting_manager_id.employee_first_name", read_only=True
    )
    reporting_manager_last_name = serializers.CharField(
        source="reporting_manager_id.employee_last_name", read_only=True
    )
    work_type_name = serializers.CharField(
        source="work_type_id.work_type", read_only=True
    )
    company_name = serializers.CharField(source="company_id.company", read_only=True)
    tags = serializers.SerializerMethodField()

    def get_tags(self, obj):
        return [
            {"id": tag.id, "title": tag.title, "color": tag.color}
            for tag in obj.tags.all()
        ]

    class Meta:
        model = EmployeeWorkInformation
        fields = "__all__"


class EmployeeBankDetailsSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeBankDetails
        fields = "__all__"


class EmployeeTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeType
        fields = "__all__"


class EmployeeBulkUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employee
        # fields = [
        #     'employee_last_name',
        #     'address',
        #     'country',
        #     'state',
        #     'city',
        #     'zip',
        #     'dob',
        #     'gender',
        #     'qualification',
        #     'experience',
        #     'marital_status',
        #     'children',
        # ]
        fields = [
            "employee_last_name",
        ]


class DisciplinaryActionSerializer(serializers.ModelSerializer):
    # Replies in from the employees named on the action.
    response_count = serializers.SerializerMethodField()
    # Names for the screen, alongside the employee_id and action ids.
    employees_detail = serializers.SerializerMethodField()
    action_title = serializers.CharField(source="action.title", read_only=True)
    action_type = serializers.CharField(source="action.action_type", read_only=True)

    class Meta:
        model = DisciplinaryAction
        fields = "__all__"
        # Set only by lifting the suspension.
        read_only_fields = ("lifted_on",)

    def get_response_count(self, obj):
        return obj.responses.count()

    def get_employees_detail(self, obj):
        return [
            {"id": employee.id, "name": employee.get_full_name()}
            for employee in obj.employee_id.all()
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        action = attrs.get("action") or getattr(self.instance, "action", None)
        start_date = attrs.get(
            "start_date", getattr(self.instance, "start_date", None)
        )
        # Suspensions and dismissals run from a start date; the sign-in
        # scheduler cannot place one without it.
        if action and action.action_type not in Actiontype.NON_BLOCKING and not start_date:
            raise serializers.ValidationError(
                {"start_date": _("Choose the date this action starts.")}
            )
        if action and action.action_type == "suspension":
            unit = attrs.get("unit_in", getattr(self.instance, "unit_in", "days"))
            if unit == "hours":
                hours = attrs.get("hours", getattr(self.instance, "hours", None))
                if not hours or hours == "00:00":
                    raise serializers.ValidationError(
                        {"hours": _("Enter how long the suspension lasts.")}
                    )
            else:
                # No number of days means until further notice.
                days = attrs.get("days", getattr(self.instance, "days", None))
                if days is not None and days < 1:
                    raise serializers.ValidationError(
                        {"days": _("Enter at least one day.")}
                    )
        return attrs


class PolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = Policy
        fields = "__all__"


class DocumentRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentRequest
        fields = "__all__"


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = "__all__"


class EmployeeSelectorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employee
        fields = [
            "id",
            "employee_first_name",
            "employee_last_name",
            "badge_id",
            "employee_profile",
        ]
