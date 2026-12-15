"""
Da de alta una empresa nueva (tenant) con su administrador inicial.

    python manage.py crear_empresa --nombre "Transportes Sur" --slug transur --admin admin.transur

Crea, en una sola transacción:
  - la empresa, con dominio <slug>.omegasm.com.ar (o el indicado con --dominio);
  - los grupos de permisos iniciales (Empleados y Administración);
  - el usuario administrador y su acceso a la empresa.

La contraseña del administrador se pide por consola (o se toma de la variable
de entorno OMEGA_ADMIN_PASSWORD), nunca como argumento: así no queda en el
historial de la terminal. Si el usuario ya existe (por ejemplo, alguien que
administra varias empresas), solo se le da acceso a la nueva y se conserva
su contraseña.

Todas las empresas comparten la base de datos: no hay que migrar nada ni
tocar la configuración. La empresa queda accesible apenas se crea.
"""

import os
import re
from getpass import getpass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from Tenancy.context import tenant_context
from Tenancy.models import Tenant, TenantMembership
from Users.models import CLAVES_SECCIONES, PermissionGroup

GRUPOS_INICIALES = [
    ("Empleados", "Acceso al portal del empleado.", ["portal"]),
    ("Administración", "Gestión administrativa completa.", [c for c in CLAVES_SECCIONES if c != "portal"]),
]

SLUG_VALIDO = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class Command(BaseCommand):
    help = "Da de alta una empresa nueva con su administrador inicial."

    def add_arguments(self, parser):
        parser.add_argument("--nombre", required=True, help="Razón social o nombre visible.")
        parser.add_argument("--slug", required=True, help="Identificador corto: también es el subdominio.")
        parser.add_argument("--dominio", help="Por defecto <slug>.<dominio base>.")
        parser.add_argument("--admin", help="Usuario administrador inicial (nuevo o existente).")
        parser.add_argument("--admin-email", default="")
        parser.add_argument("--sin-grupos", action="store_true", help="No crear los grupos de permisos iniciales.")

    def handle(self, *args, nombre, slug, dominio, admin, admin_email, sin_grupos, **options):
        slug = slug.strip().lower()
        if not SLUG_VALIDO.match(slug):
            raise CommandError("El slug solo admite minúsculas, números y guiones (por ejemplo: transur).")

        dominio = (dominio or f"{slug}.{settings.DOMINIO_BASE}").strip().lower()
        if Tenant.objects.filter(slug=slug).exists():
            raise CommandError(f"Ya existe una empresa con el slug «{slug}».")
        if Tenant.objects.filter(domain=dominio).exists():
            raise CommandError(f"El dominio «{dominio}» ya está asignado a otra empresa.")

        User = get_user_model()
        usuario = User.objects.filter(username=admin).first() if admin else None
        password = None
        if admin and usuario is None:
            password = os.environ.get("OMEGA_ADMIN_PASSWORD") or getpass(f"Contraseña para «{admin}»: ")
            if len(password) < 6:
                raise CommandError("La contraseña debe tener al menos 6 caracteres.")

        with transaction.atomic():
            empresa = Tenant.objects.create(
                name=nombre.strip(), slug=slug, domain=dominio,
                database_alias="default",  # base única compartida
                active=True,
            )

            grupos = []
            if not sin_grupos:
                with tenant_context(empresa.id):
                    grupos = [
                        PermissionGroup.objects.create(nombre=n, descripcion=d, secciones=s)
                        for n, d, s in GRUPOS_INICIALES
                    ]

            if admin:
                if usuario is None:
                    usuario = User.objects.create_user(
                        username=admin, email=admin_email, password=password, is_staff=True)
                    self.stdout.write(f"Usuario «{admin}» creado como administrador.")
                else:
                    self.stdout.write(f"Usuario «{admin}» ya existía: se le da acceso a la empresa.")
                membresia = TenantMembership.objects.create(user=usuario, tenant=empresa, active=True)
                administracion = next((g for g in grupos if g.nombre == "Administración"), None)
                if administracion and not usuario.is_staff:
                    membresia.grupos.add(administracion)

        self.stdout.write(self.style.SUCCESS(f"Empresa «{empresa.name}» creada (id {empresa.id})."))
        self.stdout.write(f"Acceso: https://{dominio}  (en desarrollo: http://{dominio}:4200)")
        if not admin:
            self.stdout.write("Sin administrador: un superusuario puede entrar al dominio y crearlo desde Usuarios.")
