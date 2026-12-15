from Employees.tests import TenantApiTestCase


class PrestamoAnuladoTests(TenantApiTestCase):

    def crear(self, nombre, importe):
        response = self.api.post("/api/prestamos/", {
            "person_type": "EXTERNO", "external_name": nombre, "total_amount": importe,
            "delivery_date": "2026-01-10", "first_installment_period": "2026-02-01", "installment_count": 2,
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    def test_anulado_no_suma_saldo_ni_cuotas_vencidas(self):
        self.crear("Vigente", "1000")
        anulado = self.crear("Anulado", "500")
        self.assertEqual(self.api.patch(f"/api/prestamos/{anulado}/", {"status": "ANULADO"}, format="json").status_code, 200)

        datos = self.api.get("/api/prestamos/").data
        fila = next(item for item in datos["loans"] if item["id"] == anulado)
        self.assertEqual((fila["balance"], fila["overdue_installments"], fila["next_installment"]), (0, 0, None))
        self.assertEqual(datos["kpis"]["outstanding_balance"], 1000)
        self.assertEqual(datos["kpis"]["total_lent"], 1000)
