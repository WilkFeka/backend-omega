"""
Importa los datos de una base por empresa (esquema anterior) a la base única.

Uso:
    python manage.py import_tenant_database --tenant reyser --source-db omega_reyser

Copia cada tabla empresarial conservando los ids y completando la columna
tenant_id con la empresa indicada. Toda la importación se hace en una única
transacción: si algo falla, no queda nada importado a medias.
"""

import psycopg
from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connection, transaction

from Tenancy.models import Tenant, TenantScopedModel


# Orden de importación: primero las tablas referenciadas.
MODEL_ORDER = [
    "Employees.EmployeeGroup",
    "Employees.EmployeePosition",
    "Employees.Employee",
    "Salaries.Salary",
    "Salaries.SalaryDiscount",
    "Salaries.SalaryAdditional",
    "Salaries.SalaryGarnishment",
    "Loans.Loan",
    "Loans.LoanInstallment",
    "VatRefunds.VatBeneficiary",
    "VatRefunds.VatRefundDetail",
    "Expenses.Expense",
    "Expenses.ExpenseAttachment",
    "Expenses.HomeCashSetting",
]


class Command(BaseCommand):
    help = "Importa una base de datos por empresa a la base única compartida."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="Slug de la empresa destino.")
        parser.add_argument("--source-db", required=True, help="Nombre de la base de origen.")
        parser.add_argument("--dry-run", action="store_true", help="Muestra lo que se importaría.")

    def handle(self, *args, **options):
        try:
            tenant = Tenant.objects.get(slug=options["tenant"])
        except Tenant.DoesNotExist:
            raise CommandError(f"No existe la empresa '{options['tenant']}'.")

        default = settings.DATABASES["default"]
        source = psycopg.connect(
            dbname=options["source_db"],
            user=default["USER"],
            password=default["PASSWORD"],
            host=default["HOST"],
            port=default["PORT"],
        )

        models = [apps.get_model(label) for label in MODEL_ORDER]
        missing = [
            m._meta.label for m in apps.get_models()
            if issubclass(m, TenantScopedModel) and m not in models
        ]

        try:
            with transaction.atomic():
                total = 0

                for model in models:
                    total += self.import_table(source, model, tenant, options["dry_run"])

                if options["dry_run"]:
                    transaction.set_rollback(True)
                else:
                    self.reset_sequences(models)

        finally:
            source.close()

        verb = "Se importarían" if options["dry_run"] else "Se importaron"
        self.stdout.write(self.style.SUCCESS(f"{verb} {total} registros a la empresa {tenant.name}."))

        if missing:
            self.stdout.write(f"Sin datos de origen (tablas nuevas): {', '.join(missing)}")

    def import_table(self, source, model, tenant, dry_run):
        table = model._meta.db_table

        with source.cursor() as cursor:
            cursor.execute(
                "SELECT to_regclass(%s)", [f'"{table}"']
            )

            if cursor.fetchone()[0] is None:
                self.stdout.write(f"  {table}: no existe en el origen, se omite.")
                return 0

            cursor.execute(f'SELECT * FROM "{table}" ORDER BY id')
            columns = [col.name for col in cursor.description]
            rows = cursor.fetchall()

        target_columns = {field.column for field in model._meta.concrete_fields}
        columns_to_copy = [col for col in columns if col in target_columns and col != "tenant_id"]
        indexes = [columns.index(col) for col in columns_to_copy]

        self.stdout.write(f"  {table}: {len(rows)} registros")

        if not rows or dry_run:
            return len(rows)

        ids = [row[columns.index("id")] for row in rows]

        if model.all_tenants.filter(id__in=ids).exists():
            raise CommandError(
                f"La tabla {table} de destino ya tiene registros con los mismos ids. "
                "No se importó nada."
            )

        column_sql = ", ".join(f'"{col}"' for col in columns_to_copy + ["tenant_id"])
        placeholders = ", ".join(["%s"] * (len(columns_to_copy) + 1))

        with connection.cursor() as cursor:
            cursor.executemany(
                f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders})',
                [[row[i] for i in indexes] + [tenant.id] for row in rows],
            )

        return len(rows)

    def reset_sequences(self, models):
        statements = connection.ops.sequence_reset_sql(no_style(), models)

        with connection.cursor() as cursor:
            for sql in statements:
                cursor.execute(sql)
