from django import forms
from django.utils import timezone

class DiscountForm(forms.Form):
    discount_percent = forms.IntegerField(
        min_value=1, max_value=90,
        widget=forms.NumberInput(attrs={
            "class": "border rounded px-3 py-2 w-24"
        })
    )
    discount_start = forms.DateTimeField(
        widget=forms.DateTimeInput(attrs={
            "type": "datetime-local",
            "class": "border rounded px-3 py-2"
        })
    )
    discount_end = forms.DateTimeField(
        widget=forms.DateTimeInput(attrs={
            "type": "datetime-local",
            "class": "border rounded px-3 py-2"
        })
    )

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("discount_start"), cleaned.get("discount_end")
        if start and end:
            if end <= start:
                raise forms.ValidationError("End date/time must be after the start date/time.")
            if end < timezone.now():
                raise forms.ValidationError("End date/time is in the past.")
        return cleaned

from django.core.validators import RegexValidator

from .models import Category, PromoCode

INPUT = "w-full border border-gray-300 px-3 py-2.5 text-sm focus:outline-none focus:border-black focus:ring-1 focus:ring-black"


class PromoCodeForm(forms.ModelForm):
    code = forms.CharField(
        max_length=30,
        validators=[RegexValidator(r"^[A-Za-z0-9_-]+$", "Use only letters, numbers, - and _.")],
        widget=forms.TextInput(attrs={"class": INPUT + " uppercase placeholder:normal-case", "placeholder": "e.g. SUMMER20", "autocomplete": "off"}),
    )
    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.order_by("name"),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "accent-black"}),
        help_text="Leave empty to apply to all categories.",
    )

    class Meta:
        model = PromoCode
        fields = [
            "code", "percent", "categories", "exclude_sale_items", "starts_at", "expires_at",
            "usage_limit", "once_per_customer", "min_order_amount", "is_active",
        ]
        widgets = {
            "percent": forms.NumberInput(attrs={"class": INPUT, "min": 1, "max": PromoCode.MAX_PERCENT}),
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local", "class": INPUT}, format="%Y-%m-%dT%H:%M"),
            "expires_at": forms.DateTimeInput(attrs={"type": "datetime-local", "class": INPUT}, format="%Y-%m-%dT%H:%M"),
            "usage_limit": forms.NumberInput(attrs={"class": INPUT, "min": 1, "placeholder": "Unlimited"}),
            "min_order_amount": forms.NumberInput(attrs={"class": INPUT, "min": 0, "step": "0.01", "placeholder": "No minimum"}),
            "exclude_sale_items": forms.CheckboxInput(attrs={"class": "accent-black w-4 h-4"}),
            "once_per_customer": forms.CheckboxInput(attrs={"class": "accent-black w-4 h-4"}),
            "is_active": forms.CheckboxInput(attrs={"class": "accent-black w-4 h-4"}),
        }
        labels = {
            "percent": "Discount (%)",
            "exclude_sale_items": "Skip products that are already on sale",
            "starts_at": "Starts",
            "expires_at": "Expires",
            "usage_limit": "Total uses",
            "once_per_customer": "Once per customer",
            "min_order_amount": "Minimum order (€)",
            "is_active": "Active",
        }

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        clash = PromoCode.objects.filter(code__iexact=code).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("A promo code with this name already exists.")
        return code

    def clean_percent(self):
        percent = self.cleaned_data["percent"]
        if percent > PromoCode.MAX_PERCENT:
            raise forms.ValidationError(f"The maximum is {PromoCode.MAX_PERCENT}%.")
        return percent

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("starts_at"), cleaned.get("expires_at")
        if start and end and end <= start:
            self.add_error("expires_at", "Must be after the start date.")
        if end and end < timezone.now() and not self.instance.pk:
            self.add_error("expires_at", "This date is in the past.")
        return cleaned
