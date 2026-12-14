from django.conf import settings
from django.db import models


class Tenant(models.Model):
    name = models.CharField(
        max_length=150
    )

    slug = models.SlugField(
        max_length=100,
        unique=True
    )

    domain = models.CharField(
        max_length=255,
        unique=True
    )

    database_alias = models.CharField(
        max_length=100
    )

    active = models.BooleanField(
        default=True
    )

    config = models.JSONField(
        default=dict,
        blank=True
    )

    def __str__(self):
        return self.name


class TenantMembership(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE
    )

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE
    )

    active = models.BooleanField(
        default=True
    )

    # Empleado de la empresa que corresponde a este usuario (portal del empleado)
    employee = models.ForeignKey(
        "Employees.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="memberships"
    )

    # Secciones asignadas directamente al usuario en esta empresa
    secciones = models.JSONField(
        default=list,
        blank=True
    )

    # Grupos de permisos de esta empresa a los que pertenece
    grupos = models.ManyToManyField(
        "Users.PermissionGroup",
        blank=True,
        related_name="memberships"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tenant"],
                name="unique_user_tenant"
            ),
            models.UniqueConstraint(
                fields=["employee"],
                condition=models.Q(employee__isnull=False),
                name="unique_membership_employee"
            )
        ]

    def __str__(self):
        return f"{self.user} - {self.tenant}"

# =========================================================
# REGISTROS DE CADA EMPRESA
# =========================================================

class TenantScopedManager(models.Manager):
    """
    Devuelve solo los registros de la empresa activa.

    Fuera de una solicitud (comandos de administración, migraciones) no hay
    empresa activa y el manager no filtra.
    """

    def get_queryset(self):
        from Tenancy.context import get_current_tenant_id

        queryset = super().get_queryset()
        tenant_id = get_current_tenant_id()

        if tenant_id is None:
            return queryset

        return queryset.filter(tenant_id=tenant_id)

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)

        for obj in objs:
            obj.assign_current_tenant()

        return super().bulk_create(objs, *args, **kwargs)


class TenantScopedModel(models.Model):
    """
    Base de todos los registros empresariales.

    Cada registro guarda la empresa a la que pertenece (RE-05). Al crearse
    toma la empresa activa, y las consultas por `objects` se limitan a ella
    (RNF-01). `all_tenants` permite consultar sin filtro desde comandos.
    """

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False
    )

    objects = TenantScopedManager()
    all_tenants = models.Manager()

    class Meta:
        abstract = True

    def assign_current_tenant(self):
        from Tenancy.context import get_current_tenant_id

        if self.tenant_id is None:
            self.tenant_id = get_current_tenant_id()

        if self.tenant_id is None:
            raise ValueError(
                f"No hay una empresa activa para guardar {self.__class__.__name__}."
            )

    def save(self, *args, **kwargs):
        self.assign_current_tenant()
        super().save(*args, **kwargs)
