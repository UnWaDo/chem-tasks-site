from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('reactions', '0004_tag_ordering'),
    ]

    operations = [
        migrations.AddField(
            model_name='reaction',
            name='source',
            field=models.TextField(blank=True, verbose_name='источник'),
        ),
    ]
