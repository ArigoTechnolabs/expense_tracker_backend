from rest_framework import serializers
from apps.group.models import Group, Person, GroupTransaction
from apps.group.utils import get_owner_display_name
from apps.group import messages


class PersonDetailSerializer(serializers.ModelSerializer):
    """
    Serializer for retrieving person details.
    """

    class Meta:
        model = Person
        fields = ("id", "group", "name", "email", "phone", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")


class GroupCreateSerializer(serializers.ModelSerializer):
    """
    Serializer for creating and listing groups.
    """

    people = PersonDetailSerializer(many=True, read_only=True)

    class Meta:
        model = Group
        fields = ("id", "name", "photo", "people", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")

    def validate_name(self, value):
        return value.strip()

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        return super().create(validated_data)


class PersonCreateSerializer(serializers.ModelSerializer):
    """
    Serializer for creating and listing people in a group.
    """

    class Meta:
        model = Person
        fields = ("id", "group", "name", "email", "phone", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")

    def validate_name(self, value):
        return value.strip()

    def validate_phone(self, value):
        return value.strip()

    def validate(self, attrs):
        group = attrs.get("group")
        phone = attrs.get("phone")

        if not phone or not phone.strip():
            raise serializers.ValidationError({"phone": messages.PHONE_CANNOT_BE_EMPTY})

        phone = phone.strip()

        # Check if a person with this phone already exists in this group
        # We check both active and soft-deleted persons to avoid IntegrityError
        if Person.objects.filter(group=group, phone__iexact=phone).exists():
            raise serializers.ValidationError(
                {"phone": messages.PHONE_ALREADY_IN_GROUP}
            )

        attrs["phone"] = phone
        return attrs


class GroupTransactionSerializer(serializers.ModelSerializer):
    """
    Serializer for group transactions.
    """

    person_name = serializers.SerializerMethodField()
    to_person_name = serializers.SerializerMethodField()
    category_name = serializers.ReadOnlyField(source="category.name")
    split_between_names = serializers.SerializerMethodField()

    def get_split_between_names(self, obj):
        names = [p.name for p in obj.split_between.all()]
        if obj.include_owner:
            owner_name = self._get_owner_name(obj.user)
            names.append(owner_name)
        return names

    def _get_owner_name(self, user):
        return get_owner_display_name(user)

    def get_to_person_name(self, obj):
        if obj.to_person:
            return obj.to_person.name
        return self._get_owner_name(obj.user)

    def get_person_name(self, obj):
        if obj.person:
            return obj.person.name
        return self._get_owner_name(obj.user)

    class Meta:
        model = GroupTransaction
        fields = (
            "id",
            "group",
            "person",
            "person_name",
            "to_person",
            "to_person_name",
            "category",
            "category_name",
            "type",
            "amount",
            "payment_type",
            "date",
            "note",
            "split_between",
            "split_between_names",
            "include_owner",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "user", "created_at", "updated_at")

    def validate(self, attrs):
        group = attrs.get("group")
        person = attrs.get("person")  # From Person
        to_person = attrs.get("to_person")  # To Person
        type = attrs.get("type", "expense")
        amount = attrs.get("amount", 0)

        # Ensure person belongs to group
        if person and group and person.group_id != group.id:
            raise serializers.ValidationError(messages.PERSON_NOT_IN_GROUP)

        # Ensure split participants belong to group
        split_between = attrs.get("split_between")
        if split_between and group:
            for p in split_between:
                if p.group_id != group.id:
                    raise serializers.ValidationError(
                        f"Person {p.name} does not belong to this group."
                    )

        # Ensure to_person belongs to group
        if to_person and group and to_person.group_id != group.id:
            raise serializers.ValidationError(messages.TO_PERSON_NOT_IN_GROUP)

        # Category is compulsory for expense, but optional for income
        category = attrs.get("category")
        if type == "expense" and not category:
            raise serializers.ValidationError(
                {"category": messages.CATEGORY_REQUIRED_EXPENSE}
            )

        # Validation for Income (Settlement)
        if type == "income":
            # Allow to_person to be null (represented as Owner/Logged-in User)
            if person == to_person:
                sender_label = person.name if person else "The Owner"
                raise serializers.ValidationError(
                    messages.CANNOT_SETTLE_SELF.format(sender=sender_label)
                )

            # We need current summary for this
            from apps.group.utils import calculate_group_summary

            transactions = GroupTransaction.objects.filter(group=group)
            summary = calculate_group_summary(
                group, transactions, self.context["request"].user
            )

            if person:
                sender_name = person.name
            else:
                sender_name = get_owner_display_name(self.context["request"].user)

            member = next(
                (m for m in summary["member_summary"] if m["name"] == sender_name), None
            )
            if member:
                net_balance = member.get("net_balance", 0)
                # If netBalance is negative, they owe money.
                # Settlement amount shouldn't exceed debt.
                if net_balance >= -0.01:
                    raise serializers.ValidationError(
                        messages.NO_DEBT_TO_SETTLE.format(sender=sender_name)
                    )

                debt_amount = abs(net_balance)
                if float(amount) > debt_amount + 0.01:
                    raise serializers.ValidationError(
                        messages.SETTLEMENT_EXCEEDS_DEBT.format(
                            amount=amount, debt=debt_amount
                        )
                    )

        return attrs

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        return super().create(validated_data)
