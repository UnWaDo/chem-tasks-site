from django.contrib import admin

from .models import SiteInfo, Student, StudentGroup


@admin.register(StudentGroup)
class StudentGroupAdmin(admin.ModelAdmin):
    list_display = ["name", "created_at"]


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ["full_name", "nickname", "nickname_locked", "group", "user"]
    list_filter = ["group"]
    search_fields = ["full_name", "nickname", "user__username"]


@admin.register(SiteInfo)
class SiteInfoAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return super().has_add_permission(request) and not SiteInfo.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
