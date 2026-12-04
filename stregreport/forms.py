import re

from django import forms
from django.db.models import Q
from django_select2 import forms as s2forms
from stregsystem.models import Category, Product


class CategoryReportForm(forms.Form):
    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=True,
        label="Category",
        widget=s2forms.ModelSelect2MultipleWidget(
            model=Category,
            search_fields=["name__icontains"],
            max_results=500,
            queryset=Category.objects.all(),
        ),
    )


DATE_FORMAT = '%d-%m-%Y'
# ISO dates are still accepted, so old links/bookmarks keep working
DATE_INPUT_FORMATS = [DATE_FORMAT, '%Y-%m-%d']


def split_product_ids(values):
    """["11 32, 14", "5"] -> ["11", "32", "14", "5"]: lets a pasted list of ids count as several products."""
    ids = []
    for value in values:
        ids.extend(part for part in re.split(r'[\s,;]+', str(value)) if part)
    return list(dict.fromkeys(ids))


class ProductListField(forms.ModelMultipleChoiceField):
    """Multiple products, given as separate values and/or lists of ids such as "11 32 14"."""

    def clean(self, value):
        return super().clean(split_product_ids(value or []))


class ProductSearchWidget(s2forms.ModelSelect2MultipleWidget):
    """Autocomplete that finds products by id, (part of) name, or (part of) alias (NamedProduct)."""

    model = Product
    max_results = 50

    def filter_queryset(self, request, term, queryset=None, **dependent_fields):
        if queryset is None:
            queryset = self.get_queryset()
        term = term.strip()
        if not term:
            return queryset.none()
        query = Q(name__icontains=term) | Q(named_id__name__icontains=term)
        if term.isdigit():
            query |= Q(pk=int(term))
        return queryset.filter(query).distinct().order_by('-active', 'name')

    def optgroups(self, name, value, attrs=None):
        # Ignore non-numeric submitted values, so re-rendering an invalid form doesn't crash
        value = [v for v in split_product_ids(value) if v.isdigit()]
        return super().optgroups(name, value, attrs=attrs)

    def label_from_instance(self, obj):
        aliases = ', '.join(n.name for n in obj.named_id.all())
        label = '{} - {}'.format(obj.pk, obj.name)
        if aliases:
            label += ' [{}]'.format(aliases)
        if not obj.active:
            label += ' (inaktiv)'
        return label


class SalesReportForm(forms.Form):
    products = ProductListField(
        queryset=Product.objects.all(),
        required=True,
        label="Produkter",
        widget=ProductSearchWidget(
            queryset=Product.objects.prefetch_related('named_id'),
            attrs={
                'data-placeholder': 'Søg på ID, navn eller alias, eller indsæt en liste af ID\'er',
                'style': 'width: 40em',
            },
        ),
    )
    from_date = forms.DateField(
        label="Fra",
        input_formats=DATE_INPUT_FORMATS,
        widget=forms.DateInput(format=DATE_FORMAT, attrs={'class': 'vDateField', 'size': 10}),
    )
    to_date = forms.DateField(
        label="Til",
        input_formats=DATE_INPUT_FORMATS,
        widget=forms.DateInput(format=DATE_FORMAT, attrs={'class': 'vDateField', 'size': 10}),
    )

    round_minutes = forms.IntegerField(
        label="Runde (minutter)",
        required=False,
        min_value=1,
        max_value=60,
        widget=forms.NumberInput(attrs={'style': 'width: 4em'}),
        help_text="Køb fra samme person med mindre end så mange minutter imellem regnes som én runde (til en gruppe).",
    )

    def clean(self):
        cleaned = super().clean()
        from_date, to_date = cleaned.get('from_date'), cleaned.get('to_date')
        if from_date and to_date and to_date < from_date:
            cleaned['from_date'], cleaned['to_date'] = to_date, from_date
        return cleaned

    def selected_products(self):
        """The chosen products, in the order they were picked."""
        submitted = self.fields['products'].widget.value_from_datadict(
            self.data, self.files, self.add_prefix('products')
        )
        order = {pk: i for i, pk in enumerate(split_product_ids(submitted or []))}
        return sorted(self.cleaned_data['products'], key=lambda p: order.get(str(p.pk), len(order)))
