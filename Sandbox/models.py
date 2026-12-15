from django.conf import settings
from django.db import models

from Tenancy.models import TenantScopedModel


class Scenario(TenantScopedModel):
    """
    CU-004-007 Escenario guardado de Omega Sandbox.

    Conserva una copia de la situación de base, la configuración, las reglas de
    cálculo y los resultados. Los cambios posteriores en los registros reales no
    lo alteran.
    """

    nombre = models.CharField(max_length=120)
    descripcion = models.TextField(blank=True, default="")
    periodo = models.DateField()
    base = models.JSONField()
    configuracion = models.JSONField()
    resultados = models.JSONField()
    reglas_version = models.CharField(max_length=20)
    explicacion = models.JSONField(null=True, blank=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.nombre
