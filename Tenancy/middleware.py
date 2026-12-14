from django.http import JsonResponse

from Tenancy.context import (
    reset_current_tenant,
    set_current_tenant,
)

from Tenancy.models import Tenant


class TenantMiddleware:
    """
    Identifica la empresa a partir del dominio de la solicitud.

    Todas las empresas comparten una única base de datos: la empresa
    identificada queda activa durante la solicitud y los modelos de la
    empresa (TenantScopedModel) filtran y completan sus registros con ella.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):

        host = (
            request
            .get_host()
            .split(":")[0]
            .lower()
        )

        try:
            tenant = Tenant.objects.get(
                domain=host,
                active=True
            )

        except Tenant.DoesNotExist:
            return JsonResponse(
                {
                    "detail": "Tenant inexistente"
                },
                status=404
            )

        request.tenant = tenant

        token = set_current_tenant(tenant.id)

        try:
            return self.get_response(
                request
            )

        finally:
            reset_current_tenant(token)
