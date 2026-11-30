from django.urls import path
from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path("collection/", views.collection, name="collection"),
    path("collection/new/", views.collection, {"filter_type": "new"}, name="new_products"),
    path("collection/sale/", views.collection, {"filter_type": "sale"}, name="sale_products"),
    path("collection/<slug:slug>/", views.collection, name="collection"),
    path('search/', views.search, name='search'),
    path("search/suggestions/", views.search_suggestions, name="search_suggestions"),
    path('returns', views.returns, name='returns'),
    path("add-products/", views.add_product, name="add_product"),
    path("drafts/", views.draft_products, name="draft_products"),
    path("product/<int:id>/add-draft/", views.add_to_draft, name="add_to_draft"),
    path("product/<int:id>/edit/", views.edit_product, name="edit_product"),
    path("product/search/", views.related_products_search, name="related_products_search"),
    path("product/manage-discounts/", views.product_discount_manage, name="product_discount_manage"),
    path("product/manage-discounts/promo-codes/", views.promo_codes, name="promo_codes"),
    path("tags/create/", views.create_tag, name="create_tag"),
    path("product/<int:id>/", views.product_by_id, name="product_by_id"),
    path("product/<slug:slug>/", views.product_detail, name="product"),
]
