from django.contrib import admin

from .models import Agent, AgentLedger


@admin.register(Agent)
class AgentAdmin(admin.ModelAdmin):
    list_display = ["name", "user", "commission_percent", "credit_limit", "balance"]


@admin.register(AgentLedger)
class AgentLedgerAdmin(admin.ModelAdmin):
    """Add a negative amount here when an agent pays you (a settlement)."""

    list_display = ["created_at", "agent", "amount", "booking", "note"]
    list_filter = ["agent"]
    raw_id_fields = ["booking"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
