import re
from decimal import Decimal

from django.db.models import Avg, Count, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from clientes.models import Cliente
from fidelizacion.models import BeneficioInactividad, Promocion, ReglaInactividad
from fidelizacion.services import clientes_inactivos
from ordenes.models import HistorialOrden, Orden, OrdenServicio, Prenda
from core.listas import buscar_por_palabras
from ordenes.estimacion import transiciones
from ordenes.movimiento import con_movimiento
from pagos.models import Pago
from satisfaccion.models import Calificacion

CERO = Decimal("0")
DEVUELTO = re.compile(r"^\$(\d+(?:\.\d+)?)")
NOTA_SERVICIOS = (
    "Se calcula con las ordenes que pasaron a Recibida en el periodo, mientras que la venta "
    "es lo cobrado: un pago cubre la orden completa, asi que pueden no coincidir."
)


def dinero(valor):
    return f"{Decimal(valor):.2f}"


def _monto_devuelto(detalle):
    """La devolucion solo queda escrita en el historial: "$<monto> devueltos al cliente..."."""
    coincide = DEVUELTO.match(detalle)
    return Decimal(coincide[1]) if coincide else CERO


def ventas(periodo):
    """Lo cobrado en el periodo: pagos menos devoluciones, cada uno en el dia en que se registro."""
    pagos = Pago.objects.filter(creado_en__gte=periodo.inicio, creado_en__lt=periodo.fin)
    cobrado = {
        fila["dia"]: fila["total"]
        for fila in pagos.annotate(dia=TruncDate("creado_en")).values("dia").annotate(total=Sum("monto"))
    }
    devuelto = {}
    por_orden = {}
    for orden_id, monto in pagos.values("orden").annotate(total=Sum("monto")).values_list("orden", "total"):
        por_orden[orden_id] = monto
    devoluciones = HistorialOrden.objects.filter(
        tipo_evento=HistorialOrden.TipoEvento.DEVOLUCION,
        fecha__gte=periodo.inicio,
        fecha__lt=periodo.fin,
    ).values_list("fecha", "detalle", "orden")
    for fecha, detalle, orden_id in devoluciones:
        dia = timezone.localtime(fecha).date()
        monto = _monto_devuelto(detalle)
        devuelto[dia] = devuelto.get(dia, CERO) + monto
        por_orden[orden_id] = por_orden.get(orden_id, CERO) - monto

    por_dia = [
        {"fecha": dia.isoformat(), "total": dinero(cobrado.get(dia, CERO) - devuelto.get(dia, CERO))}
        for dia in periodo.dias
    ]
    total = sum(cobrado.values(), CERO) - sum(devuelto.values(), CERO)
    return {
        "periodo": periodo.como_dict(),
        "total": dinero(total),
        "por_dia": por_dia,
        "por_orden": _por_orden(por_orden, periodo) if periodo.tipo == "dia" else [],
        "sin_datos": not cobrado and not devuelto,
    }


def _concepto(orden, monto, pagado_antes, metodos):
    """Por que entro ese valor, en pocas palabras: abono, saldo, pago completo, devolucion o descuentos."""
    if monto < 0:
        # Se devuelve lo pagado al cancelar la orden, o el excedente al entregar si un descuento bajo el total.
        if orden.estado == Orden.Estado.CANCELADA:
            return "Devolucion · orden cancelada"
        if orden.descuento_puntos > 0:
            return "Devolucion · se pago de mas por el descuento de puntos"
        if orden.descuento > 0:
            return "Devolucion · se pago de mas por el descuento"
        return "Devolucion · se pago de mas"
    if pagado_antes + monto >= orden.valor_total:
        partes = ["Pago completo" if pagado_antes == 0 else "Saldo"]
    else:
        partes = ["Abono"]
    if orden.descuento_puntos > 0:
        partes.append("descuento por puntos")
    if orden.descuento > 0:
        partes.append("descuento")
    if metodos:
        partes.append(" y ".join(sorted(metodos)))
    return " · ".join(partes)


def _por_orden(montos, periodo):
    """Lo que entro por cada orden ese dia (un abono, el saldo o todo), que sumado da la venta del dia."""
    ordenes = Orden.objects.filter(pk__in=montos).select_related("cliente").order_by("id")
    antes = {
        fila["orden"]: fila["total"]
        for fila in Pago.objects.filter(orden__in=montos, creado_en__lt=periodo.inicio)
        .values("orden")
        .annotate(total=Sum("monto"))
    }
    metodos = {}
    for orden_id, metodo in Pago.objects.filter(
        orden__in=montos, creado_en__gte=periodo.inicio, creado_en__lt=periodo.fin
    ).values_list("orden", "metodo"):
        metodos.setdefault(orden_id, set()).add(metodo)
    return [
        {
            "id": orden.id,
            "codigo": orden.codigo,
            "cliente": orden.cliente.nombre_completo,
            "documento": orden.cliente.documento,
            "valor": dinero(montos[orden.id]),
            "concepto": _concepto(orden, montos[orden.id], antes.get(orden.id, CERO), metodos.get(orden.id, set())),
        }
        for orden in ordenes
    ]


def _lineas_recibidas(periodo):
    return OrdenServicio.objects.filter(
        prenda__orden__abono_alcanzado_en__range=(periodo.desde, periodo.hasta)
    ).exclude(prenda__orden__estado=Orden.Estado.CANCELADA)


def _ordenados(filas, limite):
    filas.sort(key=lambda fila: (-fila["cantidad"], -Decimal(fila["valor"]), fila["nombre"]))
    return filas[:limite]


def servicios_y_prendas(periodo, limite):
    lineas = _lineas_recibidas(periodo)
    servicios = [
        {
            "id": fila["tarifa__servicio_id"],
            "nombre": fila["tarifa__servicio__nombre"],
            "cantidad": fila["cantidad"],
            "valor": dinero(fila["valor"]),
        }
        for fila in lineas.values("tarifa__servicio_id", "tarifa__servicio__nombre").annotate(
            cantidad=Sum("prenda__cantidad"), valor=Sum("valor_aplicado")
        )
    ]
    valor_por_tipo = {
        fila["prenda__tipo_prenda_id"]: fila["valor"]
        for fila in lineas.values("prenda__tipo_prenda_id").annotate(valor=Sum("valor_aplicado"))
    }
    prendas = (
        Prenda.objects.filter(orden__abono_alcanzado_en__range=(periodo.desde, periodo.hasta))
        .exclude(orden__estado=Orden.Estado.CANCELADA)
        .values("tipo_prenda_id", "tipo_prenda__nombre")
        .annotate(cantidad=Sum("cantidad"))
    )
    tipos_de_prenda = [
        {
            "id": fila["tipo_prenda_id"],
            "nombre": fila["tipo_prenda__nombre"],
            "cantidad": fila["cantidad"],
            "valor": dinero(valor_por_tipo.get(fila["tipo_prenda_id"], CERO)),
        }
        for fila in prendas
    ]
    return {
        "periodo": periodo.como_dict(),
        "servicios": _ordenados(servicios, limite),
        "tipos_de_prenda": _ordenados(tipos_de_prenda, limite),
        "sin_datos": not servicios and not tipos_de_prenda,
        "nota": NOTA_SERVICIOS,
    }


def clientes_frecuentes(periodo, limite):
    filas = (
        Orden.objects.exclude(estado=Orden.Estado.CANCELADA)
        .filter(creado_en__gte=periodo.inicio, creado_en__lt=periodo.fin)
        .values("cliente_id", "cliente__nombre_completo", "cliente__documento")
        .annotate(ordenes=Count("id"))
        .order_by("-ordenes", "cliente__nombre_completo", "cliente_id")[:limite]
    )
    clientes = [
        {
            "id": fila["cliente_id"],
            "nombre_completo": fila["cliente__nombre_completo"],
            "documento": fila["cliente__documento"],
            "ordenes": fila["ordenes"],
        }
        for fila in filas
    ]
    return {"periodo": periodo.como_dict(), "clientes": clientes, "sin_datos": not clientes}


ESTADOS_EN_ORDEN = (
    Orden.Estado.EN_ESPERA,
    Orden.Estado.RECIBIDA,
    Orden.Estado.CLASIFICADA,
    Orden.Estado.EN_PROCESO,
    Orden.Estado.CON_NOVEDAD,
    Orden.Estado.CONTROL_CALIDAD,
    Orden.Estado.LISTA,
    Orden.Estado.ENTREGADA,
    Orden.Estado.CANCELADA,
)


def ordenes_por_estado():
    cuenta = dict(Orden.objects.values_list("estado").annotate(total=Count("id")))
    estados = [
        {"estado": estado.value, "ordenes": cuenta.get(estado.value, 0)} for estado in ESTADOS_EN_ORDEN
    ]
    return {"estados": estados, "total": sum(fila["ordenes"] for fila in estados)}


def estado_al_cierre(orden, fin):
    """El estado que tenia la orden justo antes de `fin`, segun los cambios de su historial."""
    estado = Orden.Estado.EN_ESPERA.value
    for fecha, destino in transiciones(orden):
        if fecha >= fin:
            break
        estado = destino
    return estado


CAMPOS_DE_BUSQUEDA = ("codigo", "cliente__nombre_completo", "cliente__documento", "cliente__telefono")


def ordenes_del_periodo(periodo, estado, buscar, limite):
    """Cada orden con movimiento en el periodo, en la etapa en que quedo al cerrar (la ultima del periodo).

    Una orden que hoy paso de "En espera" a "Entregada" sale solo como entregada; mirando ayer, sale donde
    quedo ayer.
    """
    ordenes = con_movimiento(
        Orden.objects.select_related("cliente").prefetch_related("historial"), periodo.inicio, periodo.fin
    )
    ordenes = buscar_por_palabras(ordenes, buscar, CAMPOS_DE_BUSQUEDA).order_by("-id")
    filas = [(orden, estado_al_cierre(orden, periodo.fin)) for orden in ordenes]
    cuenta = {}
    for _, etapa in filas:
        cuenta[etapa] = cuenta.get(etapa, 0) + 1
    elegidas = [(orden, etapa) for orden, etapa in filas if not estado or etapa == estado]
    return {
        "periodo": periodo.como_dict(),
        "total": len(filas),
        "estados": [{"estado": e.value, "ordenes": cuenta.get(e.value, 0)} for e in ESTADOS_EN_ORDEN],
        "total_estado": len(elegidas),
        "resultados": [
            {
                "id": orden.pk,
                "codigo": orden.codigo,
                "cliente": orden.cliente.nombre_completo,
                "estado": etapa,
                "valor_total": dinero(orden.valor_total),
            }
            for orden, etapa in elegidas[:limite]
        ],
    }


def fidelizacion(periodo, hoy):
    clientes = dict(Cliente.objects.values_list("clasificacion").annotate(total=Count("id")))
    periodos_activos = ReglaInactividad.objects.filter(activa=True).values_list(
        "dias_sin_compra", flat=True
    )
    return {
        "periodo": periodo.como_dict(),
        "clientes_por_clasificacion": [
            {"clasificacion": clase.value, "clientes": clientes.get(clase.value, 0)}
            for clase in Cliente.Clasificacion
        ],
        "puntos_en_circulacion": Cliente.objects.aggregate(total=Sum("puntos"))["total"] or 0,
        "promociones_vigentes": Promocion.objects.filter(
            activa=True, vigente_desde__lte=hoy, vigente_hasta__gte=hoy
        ).count(),
        "puntos_por_inactividad": BeneficioInactividad.objects.filter(
            otorgado_en__gte=periodo.inicio, otorgado_en__lt=periodo.fin
        ).aggregate(total=Sum("puntos"))["total"]
        or 0,
        "clientes_inactivos": len(clientes_inactivos(min(periodos_activos), hoy))
        if periodos_activos
        else None,
    }


def calificaciones(periodo):
    """Cuantos clientes dieron cada cantidad de estrellas en el periodo, de 1 a 5."""
    del_periodo = Calificacion.objects.filter(creada_en__gte=periodo.inicio, creada_en__lt=periodo.fin)
    por_estrellas = dict(del_periodo.values_list("estrellas").annotate(cantidad=Count("id")))
    total = sum(por_estrellas.values())
    promedio = del_periodo.aggregate(promedio=Avg("estrellas"))["promedio"]
    return {
        "periodo": periodo.como_dict(),
        "total": total,
        "promedio": None if promedio is None else round(promedio, 1),
        "estrellas": [
            {
                "estrellas": n,
                "cantidad": por_estrellas.get(n, 0),
                "porcentaje": round(por_estrellas.get(n, 0) * 100 / total, 1) if total else 0,
            }
            for n in range(1, 6)
        ],
        "sin_datos": total == 0,
    }
