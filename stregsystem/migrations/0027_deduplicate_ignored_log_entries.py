from django.contrib.admin.models import CHANGE
from django.db import migrations
from django.db.models import Min

IGNORED_MESSAGE = "Ignored"
CHUNK_SIZE = 1000


def deduplicate_ignored_log_entries(apps, schema_editor):
    """Every autopayment run used to log each ignored MobilePayment again."""
    database = schema_editor.connection.alias
    ContentType = apps.get_model("contenttypes", "ContentType")
    LogEntry = apps.get_model("admin", "LogEntry")

    mobilepayment_content_type = (
        ContentType.objects.using(database)
        .filter(app_label="stregsystem", model="mobilepayment")
        .values_list("pk", flat=True)
        .first()
    )
    if mobilepayment_content_type is None:
        return

    ignored_entries = LogEntry.objects.using(database).filter(
        content_type_id=mobilepayment_content_type,
        action_flag=CHANGE,
        change_message=IGNORED_MESSAGE,
    )
    # LogEntry orders by -action_time, which order_by() has to clear so the rows group by object_id alone.
    first_entries = list(
        ignored_entries.order_by().values("object_id").annotate(first_pk=Min("pk")).values_list("object_id", "first_pk")
    )
    # Chunked, and committed per chunk by atomic=False: one DELETE of every spam row would overrun
    # max_allowed_packet through the IN lists and hold a single large undo transaction on MySQL.
    for start in range(0, len(first_entries), CHUNK_SIZE):
        chunk = first_entries[start : start + CHUNK_SIZE]
        ignored_entries.filter(object_id__in=[object_id for object_id, _ in chunk]).exclude(
            pk__in=[first_pk for _, first_pk in chunk]
        ).delete()


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ("admin", "0003_logentry_add_action_flag_choices"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("stregsystem", "0026_intent"),
    ]

    operations = [
        migrations.RunPython(deduplicate_ignored_log_entries, migrations.RunPython.noop),
    ]
