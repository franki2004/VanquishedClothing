from django import template

from orders.models import Order, OrderItem
from store.models import Product

register = template.Library()


@register.simple_tag
def dashboard_stats():
    return {
        "pending_orders": Order.objects.filter(status="pending").count(),
        "pending_returns": OrderItem.objects.filter(return_status="requested").count(),
        "drafts": Product.objects.filter(status="draft").count(),
    }
