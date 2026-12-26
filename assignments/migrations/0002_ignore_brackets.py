from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('assignments', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='assignment',
            name='ignore_brackets',
            field=models.BooleanField(default=False, verbose_name='не учитывать скобки в формулах'),
        ),
        migrations.AddField(
            model_name='assignmentitem',
            name='ignore_brackets',
            field=models.BooleanField(blank=True, null=True, verbose_name='не учитывать скобки в формулах'),
        ),
    ]
