"""
Administración de permisos (RF de seguridad / roles).

Cada usuario accede a una empresa mediante su TenantMembership. Lo que puede
ver dentro de esa empresa se arma con:

    - las secciones asignadas directamente al usuario, y
    - las secciones de los grupos de permisos a los que pertenece.

Los administradores (is_staff) y superusuarios acceden a todo.
"""

from django.db import models

from Tenancy.models import TenantScopedModel


# Catálogo de secciones del sistema: (clave, nombre, descripción, ícono)
SECCIONES = [
    ("inicio", "Inicio", "Tablero con el resumen de efectivo y totales del período.", "pi pi-home"),
    ("sandbox", "Omega Sandbox", "Simulación de escenarios de sueldos y gastos, con asistencia opcional de IA.", "pi pi-sparkles"),
    ("dashboard", "Dashboard histórico", "Evolución de sueldos, reintegros, préstamos y gastos, con variaciones entre períodos.", "pi pi-chart-bar"),
    ("empleados", "Empleados", "Legajos, vacaciones, horarios, grupos y cargos.", "pi pi-id-card"),
    ("sueldos", "Sueldos", "Liquidación de sueldos, descuentos, adicionales y embargos.", "pi pi-wallet"),
    ("prestamos", "Préstamos", "Préstamos al personal y sus cuotas.", "pi pi-money-bill"),
    ("reintegro_iva", "Reintegro IVA", "Beneficiarios y detalle de reintegros de IVA.", "pi pi-percentage"),
    ("gastos", "Gastos", "Gastos de la empresa y sus comprobantes.", "pi pi-credit-card"),
    ("usuarios", "Usuarios y permisos", "Alta de usuarios, grupos y permisos.", "pi pi-users"),
    ("configuracion", "Configuración", "Parámetros generales de la empresa.", "pi pi-cog"),
    ("portal", "Portal del empleado", "Sus datos, saldo y solicitudes de vacaciones y horarios.", "pi pi-user"),
]

CLAVES_SECCIONES = [clave for clave, *_ in SECCIONES]


def normalizar_secciones(valores):
    """Devuelve (secciones válidas sin repetir y en orden del catálogo, claves inválidas)."""
    if valores is None:
        return [], []

    if not isinstance(valores, (list, tuple)):
        return [], ["formato"]

    recibidas = {str(valor) for valor in valores}
    invalidas = sorted(recibidas - set(CLAVES_SECCIONES))

    return [clave for clave in CLAVES_SECCIONES if clave in recibidas], invalidas


class PermissionGroup(TenantScopedModel):
    """Grupo de permisos de una empresa (por ejemplo: Empleados, Administración)."""

    nombre = models.CharField(max_length=80)
    descripcion = models.CharField(max_length=255, blank=True)
    secciones = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "PermissionGroups"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "nombre"],
                name="unique_permission_group_name_per_tenant",
            )
        ]

    def __str__(self):
        return self.nombre
