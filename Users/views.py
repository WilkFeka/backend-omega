import traceback
import pprint as pp

from django.contrib.auth import authenticate, get_user_model, login, logout
from django.db import IntegrityError, transaction
from django.middleware.csrf import get_token
from django.views.decorators.csrf import csrf_protect

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import APIView

from Employees.models import Employee
from Tenancy.models import TenantMembership

from .models import SECCIONES, PermissionGroup, normalizar_secciones
from .permissions import (
    es_administrador,
    membership_actual,
    requiere_seccion,
    secciones_efectivas,
)


User = get_user_model()

# ====================== CSRF ======================

@api_view(["GET"])
def csrf(request):
    csrf_token = get_token(request)

    return Response({
        "detail": "CSRF cookie set",
        "csrf_token": csrf_token
    })


# ====================== LOGIN ======================

@api_view(["POST"])
@csrf_protect
def login_view(request):
    try:
        data = request.data

        username = data.get("username")
        password = data.get("password")
        remember_me = data.get("remember_me", False)

        if not username or not password:
            return Response(
                {"detail": "Username y password son obligatorios"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Autenticar
        user = authenticate(request, username=username, password=password)

        if user is None:
            return Response(
                {"detail": "Credenciales inválidas"},
                status=status.HTTP_401_UNAUTHORIZED
            )

        if not user.is_active:
            return Response(
                {"detail": "Usuario inactivo"},
                status=status.HTTP_403_FORBIDDEN
            )

        # Validar acceso al tenant
        has_access = (
            user.is_superuser
            or TenantMembership.objects.using("default").filter(
                user=user,
                tenant=request.tenant,
                active=True
            ).exists()
        )

        if not has_access:
            return Response(
                {"detail": "No tenés acceso a esta empresa"},
                status=status.HTTP_403_FORBIDDEN
            )

        # Login
        login(request, user)

        request.session["tenant_id"] = request.tenant.id

        if remember_me:
            request.session.set_expiry(60 * 60 * 24 * 30)
        else:
            request.session.set_expiry(0)

        # Django rota el CSRF al hacer login
        csrf_token = get_token(request)

        return Response({
            "id": user.id,
            "username": user.get_username(),
            "email": user.email,
            "csrf_token": csrf_token,
            "tenant": {
                "id": request.tenant.id,
                "name": request.tenant.name,
                "slug": request.tenant.slug
            },
            "permisos": permisos_de_sesion(request)
        })

    except Exception:
        pp.pprint(traceback.format_exc())

        return Response(
            {"detail": "Error interno del servidor"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# ====================== LOGOUT ======================

@api_view(["POST"])
@csrf_protect
def logout_view(request):
    try:
        logout(request)

        return Response({
            "detail": "Sesión cerrada"
        })

    except Exception:
        pp.pprint(traceback.format_exc())

        return Response(
            {"detail": "Error interno del servidor"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# ====================== ME ======================

@api_view(["GET"])
def me(request):
    try:
        if not request.user.is_authenticated:
            return Response(
                {"authenticated": False},
                status=status.HTTP_401_UNAUTHORIZED
            )

        user = request.user

        # Validar sesión del tenant actual
        session_tenant_id = request.session.get("tenant_id")

        if session_tenant_id != request.tenant.id:
            logout(request)

            return Response(
                {
                    "authenticated": False,
                    "detail": "La sesión no pertenece a esta empresa"
                },
                status=status.HTTP_401_UNAUTHORIZED
            )

        # Validar acceso al tenant
        has_access = (
            user.is_superuser
            or TenantMembership.objects.using("default").filter(
                user=user,
                tenant=request.tenant,
                active=True
            ).exists()
        )

        if not has_access:
            logout(request)

            return Response(
                {
                    "authenticated": False,
                    "detail": "No tenés acceso a esta empresa"
                },
                status=status.HTTP_403_FORBIDDEN
            )

        return Response({
            "authenticated": True,
            "user": {
                "id": user.id,
                "username": user.get_username(),
                "email": user.email,
                "is_staff": user.is_staff,
                "is_superuser": user.is_superuser
            },
            "tenant": {
                "id": request.tenant.id,
                "name": request.tenant.name,
                "slug": request.tenant.slug,
                "config": request.tenant.config
            },
            "permisos": permisos_de_sesion(request)
        })

    except Exception:
        pp.pprint(traceback.format_exc())

        return Response(
            {"detail": "Error interno del servidor"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# ====================== HELPERS ======================

def employee_summary(employee):
    if not employee:
        return None

    return {
        "id": employee.id,
        "nombre": employee.nombre,
        "apellido": employee.apellido,
        "estado": employee.estado,
    }


def permisos_de_sesion(request):
    membership = membership_actual(request)

    return {
        "administrador": es_administrador(request.user),
        "secciones": secciones_efectivas(request),
        "empleado": employee_summary(membership.employee if membership else None),
    }


def group_summary(group):
    return {"id": group.id, "nombre": group.nombre}


def membership_to_dict(membership):
    user = membership.user
    grupos = list(membership.grupos.all())

    efectivas = set(membership.secciones or [])

    for grupo in grupos:
        efectivas.update(grupo.secciones or [])

    return {
        "id": user.id,
        "username": user.get_username(),
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "user_active": user.is_active,
        "membership_active": membership.active,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "employee": employee_summary(membership.employee),
        "secciones": membership.secciones or [],
        "grupos": [group_summary(grupo) for grupo in grupos],
        "secciones_efectivas": (
            [clave for clave, *_ in SECCIONES]
            if es_administrador(user)
            else [clave for clave, *_ in SECCIONES if clave in efectivas]
        ),
    }


def memberships_queryset(request):
    return (
        TenantMembership.objects
        .filter(tenant=request.tenant)
        .select_related("user", "employee")
        .prefetch_related("grupos")
    )


def validar_accesos(request, data, membership=None):
    """
    Valida empleado vinculado, secciones y grupos enviados.

    Devuelve (cambios, errores). Solo incluye en `cambios` lo que vino en `data`.
    """
    cambios = {}
    errores = {}

    if "employee_id" in data:
        employee_id = data.get("employee_id")

        if employee_id in (None, "", 0):
            cambios["employee"] = None
        else:
            employee = Employee.objects.filter(id=employee_id).first()

            if not employee:
                errores["employee_id"] = "El empleado no existe en esta empresa."
            else:
                ocupado = TenantMembership.objects.filter(employee=employee)

                if membership:
                    ocupado = ocupado.exclude(id=membership.id)

                ocupado = ocupado.select_related("user").first()

                if ocupado:
                    errores["employee_id"] = (
                        f"El empleado ya está vinculado al usuario {ocupado.user.username}."
                    )
                else:
                    cambios["employee"] = employee

    if "secciones" in data:
        secciones, invalidas = normalizar_secciones(data.get("secciones"))

        if invalidas:
            errores["secciones"] = "Hay secciones inválidas."
        else:
            cambios["secciones"] = secciones

    if "grupos" in data:
        ids = data.get("grupos") or []

        if not isinstance(ids, list):
            errores["grupos"] = "Formato de grupos inválido."
        else:
            grupos = list(PermissionGroup.objects.filter(id__in=ids))

            if len(grupos) != len(set(ids)):
                errores["grupos"] = "Hay grupos de permisos inexistentes."
            else:
                cambios["grupos"] = grupos

    return cambios, errores


def aplicar_accesos(membership, cambios):
    if "employee" in cambios:
        membership.employee = cambios["employee"]

    if "secciones" in cambios:
        membership.secciones = cambios["secciones"]

    membership.save()

    if "grupos" in cambios:
        membership.grupos.set(cambios["grupos"])


def validation_error(errors):
    return Response(
        {"detail": "Revisá los campos marcados.", "errors": errors},
        status=status.HTTP_400_BAD_REQUEST
    )


# ====================== USERS ======================
# GET  /api/users/
# POST /api/users/

class UserListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("usuarios")]

    # Lista
    def get(self, request):
        memberships = memberships_queryset(request).order_by(
            "user__first_name",
            "user__last_name",
            "user__username"
        )

        users = [membership_to_dict(membership) for membership in memberships]

        return Response({
            "tenant": {
                "id": request.tenant.id,
                "name": request.tenant.name,
                "slug": request.tenant.slug
            },
            "count": len(users),
            "users": users
        })

    # Crear
    def post(self, request):
        data = request.data

        username = str(data.get("username", "")).strip()
        email = str(data.get("email", "")).strip()
        password = data.get("password")
        first_name = str(data.get("first_name", "")).strip()
        last_name = str(data.get("last_name", "")).strip()
        is_staff = bool(data.get("is_staff", False))

        cambios, errors = validar_accesos(request, data)

        if is_staff and not es_administrador(request.user):
            errors["is_staff"] = "Solo un administrador puede crear otro administrador."

        if not username:
            errors["username"] = "El username es obligatorio."

        if not password:
            errors["password"] = "La contraseña es obligatoria."
        elif len(password) < 6:
            errors["password"] = "La contraseña debe tener al menos 6 caracteres."

        if errors:
            return Response(
                {
                    "detail": "Datos inválidos",
                    "errors": errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        if User.objects.using("default").filter(username=username).exists():
            return Response(
                {"detail": "El username ya existe."},
                status=status.HTTP_409_CONFLICT
            )

        try:
            with transaction.atomic(using="default"):
                user = User.objects.db_manager("default").create_user(
                    username=username,
                    email=email,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                    is_staff=is_staff
                )

                membership = TenantMembership.objects.using("default").create(
                    user=user,
                    tenant=request.tenant,
                    active=True
                )

                aplicar_accesos(membership, cambios)

        except IntegrityError:
            pp.pprint(traceback.format_exc())

            return Response(
                {"detail": "No se pudo crear el usuario."},
                status=status.HTTP_409_CONFLICT
            )

        return Response(
            membership_to_dict(memberships_queryset(request).get(id=membership.id)),
            status=status.HTTP_201_CREATED
        )


# ====================== USER DETAIL ======================
# GET    /api/users/<id>/
# PATCH  /api/users/<id>/
# DELETE /api/users/<id>/

class UserDetailAPIView(APIView):

    permission_classes = [requiere_seccion("usuarios")]

    def get_membership(self, request, user_id):
        return memberships_queryset(request).filter(user_id=user_id).first()

    # Detalle
    def get(self, request, user_id):
        membership = self.get_membership(request, user_id)

        if not membership:
            return Response(
                {"detail": "Usuario no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(membership_to_dict(membership))

    # Modificar
    def patch(self, request, user_id):
        membership = self.get_membership(request, user_id)

        if not membership:
            return Response(
                {"detail": "Usuario no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        user = membership.user
        data = request.data

        # Quien no es administrador no puede tocar administradores ni crearlos
        if not es_administrador(request.user):
            if es_administrador(user):
                return Response(
                    {"detail": "Solo un administrador puede modificar a otro administrador."},
                    status=status.HTTP_403_FORBIDDEN
                )

            if data.get("is_staff"):
                return Response(
                    {"detail": "Solo un administrador puede otorgar el rol de administrador."},
                    status=status.HTTP_403_FORBIDDEN
                )

        cambios, errores = validar_accesos(request, data, membership)

        if errores:
            return validation_error(errores)

        # Username
        if "username" in data:
            username = str(data["username"]).strip()

            if not username:
                return Response(
                    {"detail": "El username no puede estar vacío."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            username_exists = User.objects.using("default").filter(
                username=username
            ).exclude(id=user.id).exists()

            if username_exists:
                return Response(
                    {"detail": "El username ya existe."},
                    status=status.HTTP_409_CONFLICT
                )

            user.username = username

        # Datos generales
        if "email" in data:
            user.email = str(data["email"]).strip()

        if "first_name" in data:
            user.first_name = str(data["first_name"]).strip()

        if "last_name" in data:
            user.last_name = str(data["last_name"]).strip()

        if "is_staff" in data:
            user.is_staff = bool(data["is_staff"])

        if "user_active" in data:
            user.is_active = bool(data["user_active"])

        # Password
        if data.get("password"):
            password = data["password"]

            if len(password) < 6:
                return Response(
                    {"detail": "La contraseña debe tener al menos 6 caracteres."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            user.set_password(password)

        # Membership
        if "membership_active" in data:
            new_active = bool(data["membership_active"])

            if user.id == request.user.id and not new_active:
                return Response(
                    {"detail": "No podés desactivar tu propio acceso."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            membership.active = new_active

        try:
            with transaction.atomic(using="default"):
                user.save(using="default")
                aplicar_accesos(membership, cambios)

        except IntegrityError:
            pp.pprint(traceback.format_exc())

            return Response(
                {"detail": "No se pudo actualizar el usuario."},
                status=status.HTTP_409_CONFLICT
            )

        return Response(membership_to_dict(self.get_membership(request, user_id)))

    # Desactivar acceso al tenant
    def delete(self, request, user_id):
        membership = self.get_membership(request, user_id)

        if not membership:
            return Response(
                {"detail": "Usuario no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        if es_administrador(membership.user) and not es_administrador(request.user):
            return Response(
                {"detail": "Solo un administrador puede desactivar a otro administrador."},
                status=status.HTTP_403_FORBIDDEN
            )

        if membership.user_id == request.user.id:
            return Response(
                {"detail": "No podés eliminar tu propio acceso."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # No eliminamos el User global, solo desactivamos el acceso al tenant.
        membership.active = False
        membership.save(using="default", update_fields=["active"])

        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== PERMISOS ======================
# GET /api/permisos/secciones/

@api_view(["GET"])
def sections_catalog(request):
    if not request.user.is_authenticated:
        return Response(status=status.HTTP_401_UNAUTHORIZED)

    return Response({
        "secciones": [
            {"clave": clave, "nombre": nombre, "descripcion": descripcion, "icono": icono}
            for clave, nombre, descripcion, icono in SECCIONES
        ]
    })


def permission_group_to_dict(group):
    miembros = [
        {"id": membership.user_id, "username": membership.user.username}
        for membership in group.memberships.filter(tenant_id=group.tenant_id).select_related("user")
    ]

    return {
        "id": group.id,
        "nombre": group.nombre,
        "descripcion": group.descripcion,
        "secciones": group.secciones or [],
        "miembros": miembros,
    }


def validar_grupo(data, group=None):
    errores = {}
    nombre = str(data.get("nombre", group.nombre if group else "")).strip()

    if not nombre:
        errores["nombre"] = "El nombre es obligatorio."
    elif len(nombre) > 80:
        errores["nombre"] = "El nombre no puede superar los 80 caracteres."
    else:
        repetido = PermissionGroup.objects.filter(nombre__iexact=nombre)

        if group:
            repetido = repetido.exclude(id=group.id)

        if repetido.exists():
            errores["nombre"] = "Ya existe un grupo con ese nombre."

    descripcion = str(data.get("descripcion", group.descripcion if group else "") or "").strip()

    if len(descripcion) > 255:
        errores["descripcion"] = "La descripción no puede superar los 255 caracteres."

    secciones, invalidas = normalizar_secciones(
        data.get("secciones", group.secciones if group else [])
    )

    if invalidas:
        errores["secciones"] = "Hay secciones inválidas."
    elif not secciones:
        errores["secciones"] = "Seleccioná al menos una sección."

    return {"nombre": nombre, "descripcion": descripcion, "secciones": secciones}, errores


# GET  /api/permisos/grupos/
# POST /api/permisos/grupos/

class PermissionGroupListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("usuarios")]

    def get(self, request):
        groups = PermissionGroup.objects.prefetch_related("memberships__user")

        return Response({
            "count": groups.count(),
            "groups": [permission_group_to_dict(group) for group in groups],
        })

    def post(self, request):
        datos, errores = validar_grupo(request.data)

        if errores:
            return validation_error(errores)

        group = PermissionGroup.objects.create(**datos)

        return Response(permission_group_to_dict(group), status=status.HTTP_201_CREATED)


# GET    /api/permisos/grupos/<id>/
# PATCH  /api/permisos/grupos/<id>/
# DELETE /api/permisos/grupos/<id>/

class PermissionGroupDetailAPIView(APIView):

    permission_classes = [requiere_seccion("usuarios")]

    def get_group(self, group_id):
        return PermissionGroup.objects.filter(id=group_id).first()

    def get(self, request, group_id):
        group = self.get_group(group_id)

        if not group:
            return Response({"detail": "Grupo no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        return Response(permission_group_to_dict(group))

    def patch(self, request, group_id):
        group = self.get_group(group_id)

        if not group:
            return Response({"detail": "Grupo no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        datos, errores = validar_grupo(request.data, group)

        if errores:
            return validation_error(errores)

        for campo, valor in datos.items():
            setattr(group, campo, valor)

        group.save()

        return Response(permission_group_to_dict(group))

    def delete(self, request, group_id):
        group = self.get_group(group_id)

        if not group:
            return Response({"detail": "Grupo no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        # Los usuarios del grupo pierden esas secciones, pero conservan las propias.
        group.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)
