"""
Empresa (tenant) activa durante la solicitud en curso.

El middleware identifica la empresa a partir del dominio y la guarda en una
ContextVar. Los modelos que heredan de TenantScopedModel la usan para filtrar
las consultas y para completar automáticamente la empresa al guardar.
"""

from contextlib import contextmanager
from contextvars import ContextVar


_current_tenant_id = ContextVar(
    "current_tenant_id",
    default=None
)


def set_current_tenant(tenant_id):
    return _current_tenant_id.set(tenant_id)


def reset_current_tenant(token):
    _current_tenant_id.reset(token)


def get_current_tenant_id():
    return _current_tenant_id.get()


@contextmanager
def tenant_context(tenant_id):
    """Permite operar como una empresa fuera de una solicitud HTTP (comandos, tests)."""
    token = set_current_tenant(tenant_id)

    try:
        yield
    finally:
        reset_current_tenant(token)
