from django.db import transaction
from django.db.models.signals import post_save
from django.db.models import F
from django.dispatch import receiver


def after_member_save(sender, instance, created, **kwargs):
    if sender.__name__ != "Member":
        return

    # Welcome mail
    if created:
        instance.trigger_welcome_mail()
        return

    # If balance field is updated
    if kwargs.get('update_fields') and 'balance' in kwargs['update_fields']:
        _finalize_pending_intents(instance)
        return


def after_pending_signup_save(sender, instance, created, **kwargs):
    if sender.__name__ != "PendingSignup":
        return

    instance.member.trigger_welcome_mail()

    from stregsystem.models import ApprovalModel

    if instance.status == ApprovalModel.APPROVED and instance.member.signup_due_paid:
        instance.delete()


def after_intent_save(sender, instance, created, **kwargs):
    """
    Notify potential webhooks/callbacks about state change.
    TODO: Make async
    """
    if sender.__name__ != "Intent":
        return

    if not instance.webhook_url:
        return

    # Call the view internally to get the status response
    from django.test import RequestFactory
    from stregsystem.views import api_sale_intent_detailed_status

    factory = RequestFactory()
    request = factory.get('/')
    try:
        response = api_sale_intent_detailed_status(request, intent_id=instance.id)
    except Exception as e:
        print("Webhook status generation failure: %s", e)
        return

    # Forward the response to the webhook
    import hmac
    import hashlib
    import requests

    # Sign the payload
    signature = hmac.new(
        key=str(instance.secret).encode(),
        msg=response.content,
        digestmod=hashlib.sha256,
    ).hexdigest()

    try:
        requests.post(
            instance.webhook_url,
            data=response.content,
            headers={
                "Content-Type": "application/json",
                "X-Webhook-Signature": f"sha256={signature}",
            },
        )
    except requests.exceptions.RequestException as e:
        print("Webhook request failure: %s", e)

    except Exception as e:
        print("Webhook critical failure: %s", e)


def _finalize_pending_intents(member):
    from stregsystem.models import Intent, NoMoreInventoryError, Product

    pending_intents = (
        Intent.objects.filter(
            member=member,
            status=Intent.PENDING,
        )
        .select_for_update()
        .order_by('created_at')
    )  # Lock rows to prevent concurrent retries

    with transaction.atomic():
        for intent in pending_intents:
            if intent.check_intent_expired():
                continue
            try:
                intent.finalize_intent()
            except (Product.DoesNotExist, NoMoreInventoryError):
                intent.status = Intent.CANCELLED
                intent.save()
