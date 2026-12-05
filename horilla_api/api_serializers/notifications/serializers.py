from rest_framework import serializers

from notifications.models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    # `verb` is a template such as "%(employee)s replied"; `message` is the
    # text a person reads, with the names filled in and translated.
    message = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "level",
            "unread",
            "verb",
            "message",
            "description",
            "timestamp",
            "deleted",
            "data",
        ]

    def get_message(self, obj):
        try:
            return obj.get_translated_verb()
        except (KeyError, TypeError, ValueError):
            return obj.verb
