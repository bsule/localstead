from django.conf import settings
from django.db import models


class EmailVerification(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    verified_email = models.EmailField(blank=True)
    sent_at = models.DateTimeField(null=True)
