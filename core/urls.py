from django.urls import path

from . import admin_api, views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("menu/", views.MenuListView.as_view(), name="menu"),
    path("offers/today/", views.TodaysOffersView.as_view(), name="offers-today"),
    path("addons/", views.AddOnsView.as_view(), name="addons"),
    path("categories/", views.CategoryListView.as_view(), name="categories"),
    path("outlets/", views.OutletListView.as_view(), name="outlets"),
    path("pickup-slots/", views.pickup_slots, name="pickup-slots"),
    path("orders/", views.OrderCreateView.as_view(), name="order-create"),
    path("orders/mine/", views.MyOrdersView.as_view(), name="orders-mine"),
    path("auth/register/", views.RegisterView.as_view(), name="auth-register"),
    path("auth/login/", views.LoginView.as_view(), name="auth-login"),
    path("auth/logout/", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/me/", views.MeView.as_view(), name="auth-me"),
    path("auth/password/", views.ChangePasswordView.as_view(), name="auth-password"),
    path("auth/addresses/", views.AddressListCreateView.as_view(), name="addresses"),
    path("auth/addresses/<int:pk>/", views.AddressDetailView.as_view(), name="address-detail"),
    # Staff admin panel (Next.js)
    path("admin/auth/login/", admin_api.StaffLoginView.as_view(), name="admin-login"),
    path("admin/auth/me/", admin_api.StaffMeView.as_view(), name="admin-me"),
    path("admin/auth/logout/", admin_api.StaffLogoutView.as_view(), name="admin-logout"),
    path("admin/dashboard/", admin_api.AdminDashboardView.as_view(), name="admin-dashboard"),
    path("admin/orders/", admin_api.AdminOrderListView.as_view(), name="admin-orders"),
    path("admin/orders/alerts/", admin_api.AdminOrderAlertsView.as_view(), name="admin-order-alerts"),
    path("admin/orders/<str:order_id>/", admin_api.AdminOrderDetailView.as_view(), name="admin-order-detail"),
    path("admin/categories/", admin_api.AdminCategoryListView.as_view(), name="admin-categories"),
    path("admin/categories/<slug:slug>/", admin_api.AdminCategoryDetailView.as_view(), name="admin-category-detail"),
    path("admin/menu/", admin_api.AdminMenuListView.as_view(), name="admin-menu"),
    path("admin/menu/<slug:slug>/", admin_api.AdminMenuDetailView.as_view(), name="admin-menu-detail"),
    path("admin/offers/", admin_api.AdminOfferListView.as_view(), name="admin-offers"),
    path("admin/offers/<int:pk>/", admin_api.AdminOfferDetailView.as_view(), name="admin-offer-detail"),
    path("admin/outlets/", admin_api.AdminOutletListView.as_view(), name="admin-outlets"),
    path("admin/outlets/<slug:slug>/", admin_api.AdminOutletDetailView.as_view(), name="admin-outlet-detail"),
]
