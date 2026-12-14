"""Alta automática de colectivos en app.pappeletas.com tras confirmarse el pago de /alta."""
from .models import AltaEvento, DatosInvalidos
from .service import AltaService, Resultado

__all__ = ["AltaEvento", "DatosInvalidos", "AltaService", "Resultado"]
