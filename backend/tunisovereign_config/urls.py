from django.contrib import admin
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from tunisovereign_core import api_rest as api

router = DefaultRouter()
router.register("cooperatives", api.CooperativeUnitViewSet, basename="cooperative")
router.register("nodes", api.ResourceNodePlotViewSet, basename="node")
router.register("telemetry", api.TelemetryReadingViewSet, basename="telemetry")
router.register("anomalies", api.AnomalyAndForecastEventViewSet, basename="anomaly")
router.register("zk-receipts", api.OnChainZKReceiptViewSet, basename="zk-receipt")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/register/", api.RegisterView.as_view(), name="register"),
    path("api/auth/login/", api.SovereignTokenObtainPairView.as_view(), name="login"),
    path("api/auth/refresh/", TokenRefreshView.as_view(), name="token-refresh"),
    path("api/v1/darja-intent/", api.darja_intent_webhook, name="darja-intent"),
    path("api/v1/", include(router.urls)),
]
