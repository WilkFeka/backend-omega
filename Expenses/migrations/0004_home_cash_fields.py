from django.db import migrations, models
import django.db.models.deletion
import django.core.validators
from decimal import Decimal


class Migration(migrations.Migration):
    dependencies = [("Employees", "0006_employeeposition_employee_position"), ("Expenses", "0003_expense_payment_and_attachments")]

    operations = [
        migrations.AddField(model_name="expense", name="include_in_home_cash", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="expense", name="cash_group", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="cash_expenses", to="Employees.employeegroup")),
        migrations.CreateModel(
            name="HomeCashSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("period", models.DateField(unique=True)),
                ("starlink_amount", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=14, validators=[django.core.validators.MinValueValidator(Decimal("0.00"))])),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("starlink_group", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="starlink_cash_settings", to="Employees.employeegroup")),
            ],
            options={"db_table": "HomeCashSettings", "ordering": ["-period"]},
        ),
    ]
