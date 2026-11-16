
from django.contrib import admin
from .models import (
    StakeholderUser,
    CooperativeUnit,
    ResourceNodePlot,
    TelemetryReading,
    AnomalyAndForecastEvent,
    AgentLoopExecution,
    OnChainZKReceipt,
)

admin.site.register(StakeholderUser)
admin.site.register(CooperativeUnit)
admin.site.register(ResourceNodePlot)
admin.site.register(TelemetryReading)
admin.site.register(AnomalyAndForecastEvent)
admin.site.register(AgentLoopExecution)
admin.site.register(OnChainZKReceipt)
