"""
URL configuration for API_Omega project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path
import Users.views as Users_views
import Employees.views as Employees_views
import Employees.vacations as Employees_vacations
import Employees.schedules as Employees_schedules
import Employees.portal as Employees_portal
import Dashboard.views as Dashboard_views
import Sandbox.views as Sandbox_views
import Salaries.views as Salaries_views
import Loans.views as Loans_views
import VatRefunds.views as VatRefunds_views
import Expenses.views as Expenses_views

urlpatterns = [
    path('api/admin/', admin.site.urls),

    # AUTHENTICATION
    path('api/auth/csrf/', Users_views.csrf, name='csrf'),
    path('api/auth/login/', Users_views.login_view, name='login'),
    path('api/auth/logout/', Users_views.logout_view, name='logout'),
    path('api/auth/me/', Users_views.me, name='me'),

    # USERS
    path('api/users/', Users_views.UserListCreateAPIView.as_view(), name='user-list-create'),
    path('api/users/<int:user_id>/', Users_views.UserDetailAPIView.as_view(), name='user-retrieve-update-destroy'),

    # Permisos
    path('api/permisos/secciones/', Users_views.sections_catalog, name='permission-sections'),
    path('api/permisos/grupos/', Users_views.PermissionGroupListCreateAPIView.as_view(), name='permission-group-list-create'),
    path('api/permisos/grupos/<int:group_id>/', Users_views.PermissionGroupDetailAPIView.as_view(), name='permission-group-detail'),

    # Portal del empleado
    path('api/portal/', Employees_portal.PortalSummaryAPIView.as_view(), name='portal-summary'),
    path('api/portal/horarios/', Employees_portal.PortalScheduleAPIView.as_view(), name='portal-schedule'),
    path('api/portal/vacaciones/', Employees_portal.PortalVacationCreateAPIView.as_view(), name='portal-vacation-create'),
    path('api/portal/vacaciones/<int:request_id>/cancelar/', Employees_portal.PortalVacationCancelAPIView.as_view(), name='portal-vacation-cancel'),

    # EMPLEADOS
    path('api/empleados/', Employees_views.EmployeeListCreateAPIView.as_view(), name='employee-list-create'),
    path('api/empleados/opciones/', Employees_views.EmployeeOptionsAPIView.as_view(), name='employee-options'),
    path('api/empleados/<int:employee_id>/', Employees_views.EmployeeDetailAPIView.as_view(), name='employee-retrieve-update'),
    path('api/empleados/<int:employee_id>/baja/', Employees_views.EmployeeDeactivateAPIView.as_view(), name='employee-deactivate'),
    path('api/empleados/<int:employee_id>/reincorporar/', Employees_views.EmployeeReactivateAPIView.as_view(), name='employee-reactivate'),
    path('api/empleados/grupos/', Employees_views.EmployeeGroupListCreateAPIView.as_view(), name='employee-group-list-create'),
    path('api/empleados/grupos/<int:group_id>/', Employees_views.EmployeeGroupDetailAPIView.as_view(), name='employee-group-detail'),
    path('api/empleados/cargos/', Employees_views.EmployeePositionListCreateAPIView.as_view(), name='employee-position-list-create'),
    path('api/empleados/cargos/<int:position_id>/', Employees_views.EmployeePositionDetailAPIView.as_view(), name='employee-position-detail'),

    # VACACIONES (CU-001-005)
    path('api/vacaciones/', Employees_vacations.VacationRequestListCreateAPIView.as_view(), name='vacation-request-list-create'),
    path('api/vacaciones/saldos/', Employees_vacations.VacationBalanceListAPIView.as_view(), name='vacation-balance-list'),
    path('api/vacaciones/saldos/<int:employee_id>/<int:anio>/', Employees_vacations.VacationBalanceDetailAPIView.as_view(), name='vacation-balance-detail'),
    path('api/vacaciones/<int:request_id>/', Employees_vacations.VacationRequestDetailAPIView.as_view(), name='vacation-request-detail'),
    path('api/vacaciones/<int:request_id>/<str:action>/', Employees_vacations.VacationRequestActionAPIView.as_view(), name='vacation-request-action'),

    # HORARIOS (CU-001-006)
    path('api/horarios/', Employees_schedules.ScheduleMonthAPIView.as_view(), name='schedule-month'),
    path('api/horarios/aleatorio/', Employees_schedules.RandomScheduleAPIView.as_view(), name='schedule-random'),
    path('api/horarios/empleado/<int:employee_id>/', Employees_schedules.EmployeeScheduleAPIView.as_view(), name='schedule-employee'),

    # SALARIOS
  path('api/salarios/', Salaries_views.SalaryListCreateAPIView.as_view(), name='salary-list-create'),

path('api/salarios/<int:salary_id>/', Salaries_views.SalaryDetailAPIView.as_view(), name='salary-retrieve-update-destroy'),

path('api/salarios/empleado/<int:employee_id>/', Salaries_views.EmployeeSalaryAPIView.as_view(), name='employee-salary'),

path('api/salarios/<int:salary_id>/descuentos/', Salaries_views.SalaryDiscountListCreateAPIView.as_view(), name='salary-discount-list-create'),

path('api/salarios/<int:salary_id>/descuentos/<int:discount_id>/', Salaries_views.SalaryDiscountDetailAPIView.as_view(), name='salary-discount-detail'),

path('api/salarios/<int:salary_id>/adicionales/', Salaries_views.SalaryAdditionalListCreateAPIView.as_view(), name='salary-additional-list-create'),

path('api/salarios/<int:salary_id>/adicionales/<int:additional_id>/', Salaries_views.SalaryAdditionalDetailAPIView.as_view(), name='salary-additional-detail'),
path('api/salarios/<int:salary_id>/embargos/', Salaries_views.SalaryGarnishmentListCreateAPIView.as_view(), name='salary-garnishment-list-create'),
path('api/salarios/<int:salary_id>/embargos/<int:garnishment_id>/', Salaries_views.SalaryGarnishmentDetailAPIView.as_view(), name='salary-garnishment-detail'),
path('api/salarios/<int:salary_id>/documentos/', Salaries_views.SalaryDocumentListCreateAPIView.as_view(), name='salary-document-list-create'),
path('api/salarios/<int:salary_id>/documentos/<int:document_id>/', Salaries_views.SalaryDocumentDetailAPIView.as_view(), name='salary-document-detail'),
path('api/salarios/periodos/<str:periodo>/', Salaries_views.SalaryPeriodAPIView.as_view(), name='salary-period'),
path('api/sandbox/base/', Sandbox_views.SandboxBaseAPIView.as_view(), name='sandbox-base'),
path('api/sandbox/simular/', Sandbox_views.SandboxSimulateAPIView.as_view(), name='sandbox-simulate'),
path('api/sandbox/comparar/', Sandbox_views.SandboxCompareAPIView.as_view(), name='sandbox-compare'),
path('api/sandbox/ia/estado/', Sandbox_views.SandboxAiStatusAPIView.as_view(), name='sandbox-ai-status'),
path('api/sandbox/ia/proponer/', Sandbox_views.SandboxProposeAPIView.as_view(), name='sandbox-ai-propose'),
path('api/sandbox/ia/explicar/', Sandbox_views.SandboxExplainAPIView.as_view(), name='sandbox-ai-explain'),
path('api/sandbox/escenarios/', Sandbox_views.SandboxScenarioListAPIView.as_view(), name='sandbox-scenarios'),
path('api/sandbox/escenarios/<int:scenario_id>/', Sandbox_views.SandboxScenarioDetailAPIView.as_view(), name='sandbox-scenario-detail'),
path('api/dashboard/', Dashboard_views.DashboardAPIView.as_view(), name='dashboard'),
path('api/dashboard/opciones/', Dashboard_views.DashboardOptionsAPIView.as_view(), name='dashboard-options'),
path('api/dashboard/desglose/', Dashboard_views.DashboardBreakdownAPIView.as_view(), name='dashboard-breakdown'),
path('api/dashboard/movimientos/', Dashboard_views.DashboardMovementsAPIView.as_view(), name='dashboard-movements'),
path('api/dashboard/comprobantes/<str:rubro>/<int:documento_id>/', Dashboard_views.DashboardReceiptAPIView.as_view(), name='dashboard-receipt'),
path('api/dashboard/exportar/', Dashboard_views.DashboardExportAPIView.as_view(), name='dashboard-export'),
path('api/salarios/exportar/', Salaries_views.SalaryExportAPIView.as_view(), name='salary-export'),

    # PRESTAMOS
    path('api/prestamos/', Loans_views.LoanListCreateAPIView.as_view(), name='loan-list-create'),
    path('api/prestamos/<int:loan_id>/', Loans_views.LoanDetailAPIView.as_view(), name='loan-detail'),
    path('api/prestamos/<int:loan_id>/cuotas/', Loans_views.LoanInstallmentListCreateAPIView.as_view(), name='loan-installment-list-create'),
    path('api/prestamos/<int:loan_id>/cuotas/<int:installment_id>/', Loans_views.LoanInstallmentDetailAPIView.as_view(), name='loan-installment-detail'),
    # REINTEGRO IVA
    path('api/reintegros-iva/beneficiarios/', VatRefunds_views.VatBeneficiaryListCreateAPIView.as_view(), name='vat-beneficiary-list-create'),
    path('api/reintegros-iva/beneficiarios/<int:beneficiary_id>/', VatRefunds_views.VatBeneficiaryDetailAPIView.as_view(), name='vat-beneficiary-detail'),
    path('api/reintegros-iva/beneficiarios/<int:beneficiary_id>/detalles/', VatRefunds_views.VatRefundDetailListCreateAPIView.as_view(), name='vat-refund-detail-list-create'),
    path('api/reintegros-iva/beneficiarios/<int:beneficiary_id>/detalles/<int:detail_id>/', VatRefunds_views.VatRefundDetailAPIView.as_view(), name='vat-refund-detail'),
    # GASTOS
    path('api/gastos/', Expenses_views.ExpenseListCreateAPIView.as_view(), name='expense-list-create'),
    path('api/gastos/copiar-anterior/', Expenses_views.ExpenseCopyPreviousAPIView.as_view(), name='expense-copy-previous'),
    path('api/gastos/<int:expense_id>/', Expenses_views.ExpenseDetailAPIView.as_view(), name='expense-detail'),
    path('api/gastos/<int:expense_id>/comprobantes/', Expenses_views.ExpenseAttachmentListCreateAPIView.as_view(), name='expense-attachment-create'),
    path('api/gastos/<int:expense_id>/comprobantes/<int:attachment_id>/descargar/', Expenses_views.ExpenseAttachmentDetailAPIView.as_view(), name='expense-attachment-download'),
    path('api/gastos/<int:expense_id>/comprobantes/<int:attachment_id>/', Expenses_views.ExpenseAttachmentDetailAPIView.as_view(), name='expense-attachment-delete'),
    path('api/inicio/efectivo/', Expenses_views.HomeCashDashboardAPIView.as_view(), name='home-cash-dashboard'),
]
