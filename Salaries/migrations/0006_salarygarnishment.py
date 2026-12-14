from django.db import migrations, models
import django.db.models.deletion
import django.core.validators
from decimal import Decimal


class Migration(migrations.Migration):
    dependencies = [("Salaries", "0005_alter_salary_employee")]
    operations = [
        migrations.CreateModel(
            name="SalaryGarnishment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("type", models.CharField(choices=[("EMBARGO", "Embargo"), ("SUSPENSION", "Suspensión")], default="EMBARGO", max_length=12)),
                ("beneficiary_name", models.CharField(max_length=200)),
                ("beneficiary_document", models.CharField(blank=True, max_length=50)),
                ("payment_reference", models.CharField(blank=True, max_length=120)),
                ("bank_account", models.CharField(blank=True, max_length=120)),
                ("importe", models.DecimalField(decimal_places=2, max_digits=14, validators=[django.core.validators.MinValueValidator(Decimal("0.01"))])),
                ("transferred", models.BooleanField(default=False)),
                ("transfer_date", models.DateField(blank=True, null=True)),
                ("notes", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("salary", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="garnishments", to="Salaries.salary")),
            ],
            options={"db_table": "SalaryGarnishments", "ordering": ["id"]},
        )
    ]
