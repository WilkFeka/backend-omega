"""
Control de acceso por sección.

    permission_classes = [requiere_seccion("sueldos")]

da acceso completo a quien tenga la sección "sueldos" (asignada al usuario o
a alguno de sus grupos). `lectura=(...)` agrega secciones que solo pueden
consultar (GET), por ejemplo Préstamos necesita leer el listado de empleados.
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission

from Tenancy.models import TenantMembership

from .models import CLAVES_SECCIONES


def es_administrador(user):
    return bool(user.is_superuser or user.is_staff)


def membership_actual(request):
    """Membresía activa del usuario en la empresa de la solicitud (cacheada en el request)."""
    if not hasattr(request, "_omega_membership"):
        membership = None

        if request.user.is_authenticated and getattr(request, "tenant", None):
            membership = (
                TenantMembership.objects
                .select_related("employee")
                .prefetch_related("grupos")
                .filter(user=request.user, tenant=request.tenant, active=True)
                .first()
            )

        request._omega_membership = membership

    return request._omega_membership


def secciones_de_membership(membership):
    """Secciones propias + las de sus grupos."""
    if membership is None:
        return set()

    secciones = set(membership.secciones or [])

    for grupo in membership.grupos.all():
        secciones.update(grupo.secciones or [])

    return secciones & set(CLAVES_SECCIONES)


def secciones_efectivas(request):
    if es_administrador(request.user):
        return list(CLAVES_SECCIONES)

    disponibles = secciones_de_membership(membership_actual(request))

    return [clave for clave in CLAVES_SECCIONES if clave in disponibles]


def sesion_valida(request):
    user = request.user

    if not user.is_authenticated:
        return False

    # La sesión debe pertenecer a la empresa actual
    if request.session.get("tenant_id") != request.tenant.id:
        return False

    return user.is_superuser or membership_actual(request) is not None


class IsTenantAdmin(BasePermission):
    """Solo administradores de la empresa."""

    message = "Solo un administrador puede realizar esta acción."

    def has_permission(self, request, view):
        return sesion_valida(request) and es_administrador(request.user)


class SeccionPermission(BasePermission):

    secciones = ()
    lectura = ()
    message = "No tenés permiso para acceder a esta sección."

    def has_permission(self, request, view):
        if not sesion_valida(request):
            return False

        if es_administrador(request.user):
            return True

        disponibles = set(secciones_efectivas(request))

        if disponibles & set(self.secciones):
            return True

        return request.method in SAFE_METHODS and bool(disponibles & set(self.lectura))


def requiere_seccion(*secciones, lectura=()):
    for clave in (*secciones, *lectura):
        if clave not in CLAVES_SECCIONES:
            raise ValueError(f"Sección desconocida: {clave}")

    return type(
        "Requiere_" + "_".join(secciones),
        (SeccionPermission,),
        {"secciones": tuple(secciones), "lectura": tuple(lectura)},
    )
