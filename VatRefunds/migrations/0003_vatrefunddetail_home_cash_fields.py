from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("Employees", "0006_employeeposition_employee_position"), ("VatRefunds", "0002_vatbeneficiary_delivery_method")]

    operations = [
        migrations.AddField(model_name="vatrefunddetail", name="include_in_home_cash", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="vatrefunddetail", name="cash_group", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="cash_vat_refunds", to="Employees.employeegroup")),
    ]
