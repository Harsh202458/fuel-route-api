from django.db import models


class FuelStation(models.Model):
    """A truck stop from the OPIS price file, geocoded to its city's coordinates."""

    class GeoSource(models.TextChoices):
        GAZETTEER = "gazetteer", "Census gazetteer"
        FALLBACK = "fallback", "One-time external geocode"

    opis_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    price = models.FloatField(help_text="Retail price, USD per gallon")
    lat = models.FloatField()
    lon = models.FloatField()
    geo_source = models.CharField(max_length=20, choices=GeoSource.choices)

    class Meta:
        ordering = ["opis_id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price:.3f}"
