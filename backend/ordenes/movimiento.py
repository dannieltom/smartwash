from django.db.models import Q

from pagos.models import Pago

from .models import HistorialOrden


def con_movimiento(ordenes, inicio, fin):
    """Las ordenes que tuvieron algo entre `inicio` (incluido) y `fin` (excluido).

    Recibirla, pagarla, cambiarle el estado, entregarla o cancelarla cuentan; avisarle al cliente no.
    Una orden de octubre que se paga y se entrega hoy es una orden de hoy para quien lleva la caja.
    """
    con_evento = (
        HistorialOrden.objects.filter(fecha__gte=inicio, fecha__lt=fin)
        .exclude(tipo_evento=HistorialOrden.TipoEvento.NOTIFICACION)
        .values("orden")
    )
    con_pago = Pago.objects.filter(creado_en__gte=inicio, creado_en__lt=fin).values("orden")
    return ordenes.filter(
        Q(creado_en__gte=inicio, creado_en__lt=fin) | Q(pk__in=con_evento) | Q(pk__in=con_pago)
    )
