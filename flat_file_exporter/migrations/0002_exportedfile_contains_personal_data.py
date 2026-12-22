from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("flat_file_exporter", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="exportedfile",
            name="contains_personal_data",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Unknown (empty) counts as yes: files generated before 0.2.0 were never marked.",
                null=True,
                verbose_name="contains personal data",
            ),
        ),
    ]
