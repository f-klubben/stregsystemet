from typing import Any
from django.contrib import admin
from django import forms
from django.contrib.admin import helpers
from django.contrib.admin.views.autocomplete import AutocompleteJsonView
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Max
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from stregsystem.models import (
    Category,
    Member,
    News,
    Payment,
    PayTransaction,
    Product,
    Room,
    Sale,
    SaleRefund,
    MobilePayment,
    NamedProduct,
    PendingSignup,
    Theme,
    ProductNote,
    Intent,
)
from stregsystem.templatetags.stregsystem_extras import money, money_sd
from stregsystem.utils import (
    make_active_productlist_query,
    make_inactive_productlist_query,
)


def recent_refund_notes(limit=8):
    last_year = timezone.now() - timezone.timedelta(days=365)
    return [
        row["notes"]
        for row in Payment.objects.filter(sale_refund__isnull=False, timestamp__gte=last_year)
        .exclude(notes="")
        .values("notes")
        .annotate(uses=Count("id"), last_used=Max("timestamp"))
        .order_by("-uses", "-last_used")[:limit]
    ]


def log_refund(request, sale):
    LogEntry.objects.log_action(
        user_id=request.user.pk,
        content_type_id=ContentType.objects.get_for_model(Sale).pk,
        object_id=sale.pk,
        object_repr=str(sale),
        action_flag=CHANGE,
        change_message=f"Refunded {money(sale.price)}",
    )


@admin.action(description="Refund selected", permissions=["refund_sale"])
def refund_sales(modeladmin, request, queryset):
    if request.POST.get("post") != "yes":
        return TemplateResponse(
            request,
            "admin/stregsystem/refund_sales_confirmation.html",
            {
                **modeladmin.admin_site.each_context(request),
                "title": "Refund the selected sales?",
                "sales": queryset,
                "total": money_sd(sum(sale.price for sale in queryset)),
                "past_notes": recent_refund_notes(),
                "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
                "media": modeladmin.media,
                "opts": modeladmin.model._meta,
            },
        )

    note = request.POST.get("note", "").strip()
    refunded = 0
    skipped = 0

    for sale in queryset:
        if sale.is_refunded():
            skipped += 1
            continue
        try:
            sale.process_refund(request.user, notes=note)
        except Exception as e:
            messages.add_message(request, messages.ERROR, f"Sale {sale.pk} failed to refund: {e}")
            continue
        refunded += 1
        log_refund(request, sale)

    if refunded:
        messages.add_message(request, messages.SUCCESS, f"{refunded} sale(s) refunded.")
    if skipped:
        messages.add_message(request, messages.INFO, f"{skipped} sale(s) were already refunded.")


class BaseAdmin(admin.ModelAdmin):
    """
    Base admin class to add common attributes.
    Such as created_at and updated_at fields.
    """

    def _get_fields_to_display(self) -> list[str]:
        return self._get_fields_to_display_as_readonly()

    def _get_fields_to_display_as_readonly(self) -> list[str]:
        return [
            'created_at',
            'updated_at',
        ]

    def get_readonly_fields(self, request: HttpRequest, obj: Any | None = ...) -> list[str] | tuple[Any, ...]:
        return list(super().get_readonly_fields(request, obj)) + list(self._get_fields_to_display_as_readonly())

    def get_list_display(self, request) -> list[str]:
        return self._get_fields_to_display() + list(super().get_list_display(request))


class SaleAdmin(BaseAdmin):
    list_filter = ('room', 'timestamp')

    def get_list_display(self, request):
        list_display = super().get_list_display(request)
        if not self.get_queryset(request).filter(refund__isnull=False).exists():
            for field in ("get_refunded", "get_refunded_by", "get_refunded_at"):
                list_display.remove(field)

        return list_display

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("refund__refunded_by", "refund__payment")

    def _get_fields_to_display(self):
        return [
            'get_username',
            'get_fullname',
            'get_product_name',
            'get_room_name',
            'get_refunded',
            'timestamp',
            'get_price_display',
        ] + super()._get_fields_to_display()

    def _get_fields_to_display_as_readonly(self) -> list[str]:
        return [
            'get_refunded_by',
            'get_refunded_at',
        ] + super()._get_fields_to_display_as_readonly()

    def has_refund_sale_permission(self, request):
        return request.user.has_perm("stregsystem.refund_sale")

    def has_delete_permission(self, request, obj=None):
        return False

    actions = [refund_sales]
    search_fields = ['^member__username', '=product__id', 'product__name']
    valid_lookups = 'member'
    autocomplete_fields = ['member', 'product']

    class Media:
        css = {'all': ('stregsystem/select2-stregsystem.css',)}

    def get_username(self, obj):
        return obj.member.username

    get_username.short_description = "Username"
    get_username.admin_order_field = "member__username"

    def get_fullname(self, obj):
        return f"{obj.member.firstname} {obj.member.lastname}"

    get_fullname.short_description = "Full name"
    get_fullname.admin_order_field = "member__firstname"

    def get_refunded(self, obj):
        return obj.is_refunded()

    get_refunded.short_description = "Refunded"
    get_refunded.boolean = True
    get_refunded.admin_order_field = "refund__payment__timestamp"

    def get_refunded_by(self, obj):
        if obj is None or not obj.is_refunded():
            return "-"
        return obj.refund.refunded_by or "-"

    get_refunded_by.short_description = "Refunded by"
    get_refunded_by.admin_order_field = "refund__refunded_by__username"

    def get_refunded_at(self, obj):
        if obj is None or not obj.is_refunded():
            return "-"
        return obj.refund.payment.timestamp

    get_refunded_at.short_description = "Refunded at"
    get_refunded_at.admin_order_field = "refund__payment__timestamp"

    def get_product_name(self, obj):
        return obj.product.name

    get_product_name.short_description = "Product"
    get_product_name.admin_order_field = "product__name"

    def get_room_name(self, obj):
        return obj.room.name

    get_room_name.short_description = "Room"
    get_room_name.admin_order_field = "room__name"

    def save_model(self, request, obj, form, change):
        if change:
            return
        transaction = PayTransaction(obj.price)
        obj.member.fulfill(transaction)
        obj.member.save()
        super(SaleAdmin, self).save_model(request, obj, form, change)

    def get_price_display(self, obj):
        if obj.price is None:
            obj.price = 0
        return "{0:.2f} kr.".format(obj.price / 100.0)

    get_price_display.short_description = "Price"
    get_price_display.admin_order_field = "price"


class SaleRefundAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'get_refunded_at',
            'get_sale',
            'get_payment',
            'refunded_by',
            'get_note',
        ] + super()._get_fields_to_display()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('payment', 'refunded_by')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_sale(self, obj):
        return format_html(
            '<a href="{}">{}</a>', reverse('admin:stregsystem_sale_change', args=[obj.sale_id]), obj.sale_id
        )

    get_sale.short_description = "Sale"

    def get_payment(self, obj):
        return format_html(
            '<a href="{}">{}</a>', reverse('admin:stregsystem_payment_change', args=[obj.payment_id]), obj.payment_id
        )

    get_payment.short_description = "Payment"

    def get_refunded_at(self, obj):
        return obj.payment.timestamp

    get_refunded_at.short_description = "Refunded at"
    get_refunded_at.admin_order_field = "payment__timestamp"

    def get_note(self, obj):
        return obj.payment.notes or "-"

    get_note.short_description = "Note"
    get_note.admin_order_field = "payment__notes"


def toggle_active_selected_products(modeladmin, request, queryset):
    "toggles active on products, also removes deactivation date."
    # This is horrible since it does not use update, but update will
    # not do not F('active') so we are doing this. I am sorry.
    for obj in queryset:
        obj.deactivate_date = None
        obj.active = not obj.active
        obj.save()


class ProductActivatedListFilter(admin.SimpleListFilter):
    title = "activated"
    parameter_name = "activated"

    def lookups(self, request, model_admin):
        return (
            ("Yes", "Yes"),
            ("No", "No"),
        )

    def queryset(self, request, queryset):
        if self.value() == "Yes":
            return make_active_productlist_query(queryset)
        elif self.value() == "No":
            return make_inactive_productlist_query(queryset)
        else:
            return queryset


class ProductAdmin(BaseAdmin):
    search_fields = ('name', 'price', 'id')
    list_filter = (ProductActivatedListFilter, 'deactivate_date', 'price')

    def _get_fields_to_display(self):
        return [
            'activated',
            'id',
            'name',
            'get_price_display',
        ] + super()._get_fields_to_display()

    fields = (
        "name",
        "price",
        ("active", "deactivate_date"),
        ("start_date", "quantity", "get_bought"),
        "categories",
        "rooms",
        "alcohol_content_ml",
        "caffeine_content_mg",
    )

    def _get_fields_to_display_as_readonly(self) -> list[str]:
        return ["get_bought"] + super()._get_fields_to_display_as_readonly()

    actions = [toggle_active_selected_products]
    filter_horizontal = ('categories', 'rooms')

    def get_price_display(self, obj):
        if obj.price is None:
            obj.price = 0
        return "{0:.2f} kr.".format(obj.price / 100.0)

    get_price_display.short_description = "Price"
    get_price_display.admin_order_field = "price"

    def get_bought(self, obj):
        return obj.bought

    get_bought.short_description = "Bought"
    get_bought.admin_order_field = "bought"

    def activated(self, product):
        return product.is_active()

    activated.boolean = True


class NamedProductAdmin(BaseAdmin):
    search_fields = ('name',)

    def _get_fields_to_display(self):
        return [
            'name',
            'product',
        ] + super()._get_fields_to_display()

    fields = (
        'name',
        'product',
    )
    autocomplete_fields = [
        'product',
    ]


class CategoryAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'id',
            'name',
            'items_in_category',
        ] + super()._get_fields_to_display()

    def items_in_category(self, obj):
        return obj.product_set.count()


class MemberForm(forms.ModelForm):
    class Meta:
        model = Member
        exclude = []

    def clean_username(self):
        username = self.cleaned_data["username"]
        if self.instance is None or self.instance.pk is None:
            if Member.objects.filter(username__iexact=username).exists():
                raise forms.ValidationError("Brugernavnet er allerede taget")
        return username


class MemberAdmin(BaseAdmin):
    form = MemberForm
    list_filter = ('want_spam',)
    search_fields = ('username', 'firstname', 'lastname', 'email')

    def _get_fields_to_display(self):
        return [
            'username',
            'firstname',
            'lastname',
            'balance',
            'email',
            'notes',
        ] + super()._get_fields_to_display()

    # fieldsets is like fields, except that they are grouped and with descriptions
    fieldsets = (
        (
            None,
            {
                'fields': ('username', 'firstname', 'lastname', 'year', 'gender', 'email'),
                'description': "Basal information omkring fember",
            },
        ),
        (None, {'fields': ('notes',), 'description': "Studieretning + evt. andet i noter"}),
        (
            None,
            {
                'fields': ('active', 'want_spam', 'signup_due_paid', 'balance', 'undo_count', 'paired_user'),
                'description': "Lad være med at rode med disse, med mindre du ved hvad du laver ...",
            },
        ),
    )

    def save_model(self, request, obj, form, change):
        if 'username' in form.changed_data and change:
            if Member.objects.filter(username__iexact=obj.username).exclude(pk=obj.pk).exists():
                messages.add_message(request, messages.WARNING, 'Det brugernavn var allerede optaget')
        super().save_model(request, obj, form, change)

    def autocomplete_view(self, request):
        """
        @HACK: Apply the class below.
        """
        return self.AutoCompleteJsonViewCorrector.as_view(model_admin=self)(request)

    class AutoCompleteJsonViewCorrector(AutocompleteJsonView):
        """
        @HACK: We need to apply a filter to our AutoComplete (select2),
        we do this by overwriting the default behaviour, and apply our filter.
        """

        def get_queryset(self):
            qs = super().get_queryset()
            return qs.filter(active=True).order_by('username')


class PaymentAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'get_username',
            'timestamp',
            'get_amount_display',
            'get_sale',
            'is_mobilepayment',
        ] + super()._get_fields_to_display()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("sale_refund")

    valid_lookups = 'member'
    search_fields = ['member__username']
    autocomplete_fields = ['member']

    class Media:
        css = {'all': ('stregsystem/select2-stregsystem.css',)}

    def get_username(self, obj):
        return obj.member.username

    get_username.short_description = "Username"
    get_username.admin_order_field = "member__username"

    def get_amount_display(self, obj):
        return money(obj.amount)

    get_amount_display.short_description = "Amount"
    get_amount_display.admin_order_field = "amount"

    def is_mobilepayment(self, obj):
        return MobilePayment.objects.filter(payment=obj.pk).exists()

    is_mobilepayment.short_description = "From MobilePayment"
    is_mobilepayment.admin_order_field = "from_mobilepayment"
    is_mobilepayment.boolean = True

    def get_sale(self, obj):
        refund = getattr(obj, "sale_refund", None)
        if refund is None:
            return "-"
        return format_html(
            '<a href="{}">{}</a>', reverse("admin:stregsystem_sale_change", args=[refund.sale_id]), refund.sale_id
        )

    get_sale.short_description = "Sale"
    get_sale.admin_order_field = "sale_refund__sale"


class MobilePaymentAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'payment',
            'customer_name',
            'comment',
            'timestamp',
            'transaction_id',
            'get_amount_display',
            'status',
        ] + super()._get_fields_to_display()

    valid_lookups = 'member'
    search_fields = ['member__username']
    autocomplete_fields = ['member', 'payment']

    class Media:
        css = {'all': ('stregsystem/select2-stregsystem.css',)}

    def get_amount_display(self, obj):
        return money(obj.amount)

    get_amount_display.short_description = "Amount"
    get_amount_display.admin_order_field = "amount"

    # django-bug, .delete() is not called https://stackoverflow.com/questions/1471909/django-model-delete-not-triggered
    actions = ['really_delete_selected']

    def get_actions(self, request):
        actions = super(MobilePaymentAdmin, self).get_actions(request)
        del actions['delete_selected']
        return actions

    def really_delete_selected(self, _, queryset):
        for obj in queryset:
            obj.delete()

    really_delete_selected.short_description = "Delete and refund selected entries"


class LogEntryAdmin(admin.ModelAdmin):
    date_hierarchy = 'action_time'
    list_filter = ['content_type', 'action_flag']
    search_fields = ['object_repr', 'change_message', 'user__username']

    def _get_fields_to_display(self):
        return [
            'action_time',
            'user',
            'content_type',
            'object_id',
            'action_flag',
            'change_message',
            'object_repr',
        ] + super()._get_fields_to_display()

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ThemeAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'name',
            'override',
            'begin_month',
            'begin_day',
            'end_month',
            'end_day',
        ] + super()._get_fields_to_display()

    search_fields = ["name"]

    @admin.action(description="Do not force chosen themes")
    def force_unset(modeladmin, request, queryset):
        queryset.update(override=Theme.NONE)

    @admin.action(description="Force show chosen themes")
    def force_show(modeladmin, request, queryset):
        queryset.update(override=Theme.SHOW)

    @admin.action(description="Force hide chosen themes")
    def force_hide(modeladmin, request, queryset):
        queryset.update(override=Theme.HIDE)

    actions = [force_unset, force_show, force_hide]


class ProductNoteAdmin(BaseAdmin):
    search_fields = ('active', 'text')

    def _get_fields_to_display(self):
        return [
            'active',
            'text',
        ] + super()._get_fields_to_display()

    actions = [toggle_active_selected_products]


class IntentAdmin(BaseAdmin):
    def _get_fields_to_display(self):
        return [
            'status',
            'product_string',
            'member',
            'room',
            'expires_at',
            'id',
        ] + super()._get_fields_to_display()


admin.site.register(LogEntry, LogEntryAdmin)
admin.site.register(Sale, SaleAdmin)
admin.site.register(SaleRefund, SaleRefundAdmin)
admin.site.register(Member, MemberAdmin)
admin.site.register(Payment, PaymentAdmin)
admin.site.register(News)
admin.site.register(Product, ProductAdmin)
admin.site.register(NamedProduct, NamedProductAdmin)
admin.site.register(Category, CategoryAdmin)
admin.site.register(Room)
admin.site.register(MobilePayment, MobilePaymentAdmin)
admin.site.register(PendingSignup)
admin.site.register(Theme, ThemeAdmin)
admin.site.register(ProductNote, ProductNoteAdmin)
admin.site.register(Intent, IntentAdmin)
