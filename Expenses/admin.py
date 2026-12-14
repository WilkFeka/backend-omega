from django.contrib import admin
from .models import Expense, ExpenseAttachment, HomeCashSetting

admin.site.register(Expense)
admin.site.register(ExpenseAttachment)
admin.site.register(HomeCashSetting)
