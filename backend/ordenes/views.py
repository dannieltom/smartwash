import base64
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import generics, serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle
from rest_framework.views import APIView

from accounts.models import User
from clientes.models import Cliente
from core.listas import (
    FECHA,
    PAGINACION,
    ListaPaginadaMixin,
    anios_de,
    buscar_por_palabras,
    filtrar_por_fecha,
    opcion,
    pide_paginacion,
    respuesta_paginada,
)
from core.permissions import (
    AdministradorORecepcionista,
    OperarioSoloSusOrdenes,
    RecepcionEscribe,
    SoloAdministrador,
    SoloAdministradorEscribe,
    SoloOperario,
)
from fidelizacion.models import descuento_por_puntos, puntos_por_consumo
from pagos.models import Pago
from turnos.services import esta_en_turno

from .avisos import avisar_orden_lista
from .comprobantes import generar_comprobante
from .historial import operacion_sobre_orden, registrar_evento
from .models import (
    ESTADOS_FUERA_DE_BANDEJA,
    CambioConfiguracionDescuento,
    Comprobante,
    ConfiguracionDescuentoNovedad,
    DanoPrenda,
    FotoDano,
    FotoNovedad,
    HistorialOrden,
    Novedad,
    Orden,
    Prenda,
    clasificacion_por_consumo,
)
from .serializers import (
    ESTADOS_QUE_ADMITEN_LINEAS,
    ComprobanteSerializer,
    AgregarServicioSerializer,
    AsignacionSerializer,
    CambioEstadoSerializer,
    CancelacionSerializer,
    CanjePuntosSerializer,
    ConsultaPorDocumentoSerializer,
    ConsultaPublicaSerializer,
    ConfiguracionDescuentoNovedadSerializer,
    DanoPrendaSerializer,
    DecisionNovedadSerializer,
    EntregaSerializer,
    HistorialOrdenSerializer,
    NovedadEntradaSerializer,
    HistorialNovedadSerializer,
    NovedadSerializer,
    OperarioConCargaSerializer,
    nombre_usuario,
    OrdenAlertaSerializer,
    OrdenBandejaSerializer,
    OrdenConNovedadSerializer,
    OrdenHistorialClienteSerializer,
    OrdenSerializer,
    PagoDanoSerializer,
    PrendaEntradaSerializer,
    QuejaSerializer,
    agregar_prenda,
    agregar_servicio,
    asignar_operario,
    calificacion_de,
    exigir_orden_editable,
    guardar_recalculo,
    nombre_usuario,
    normalizar_documento,
    operarios_activos,
    pesos,
    registrar_danos,
    registrar_decision,
    registrar_novedades,
    sin_ceros,
)

Evento = HistorialOrden.TipoEvento


def ordenes_con_detalle():
    return Orden.objects.select_related("cliente", "calificacion").prefetch_related(
        "prendas__tipo_prenda",
        "prendas__material",
        "prendas__servicios__tarifa__servicio",
        "prendas__dano",
        "historial",
    )


PARAMETROS_DE_BUSQUEDA = (*PAGINACION, *FECHA, "estado", "desde", "hasta")
CAMPOS_DE_BUSQUEDA = ("codigo", "cliente__nombre_completo", "cliente__documento", "cliente__telefono")


class OrdenListCreateView(generics.ListCreateAPIView):
    """Sin parametros de busqueda devuelve la lista completa, como antes de la paginacion."""

    serializer_class = OrdenSerializer
    permission_classes = [RecepcionEscribe]

    def get_queryset(self):
        ordenes = ordenes_con_detalle()
        if self.request.user.rol == User.Rol.OPERARIO:
            return ordenes.filter(operario=self.request.user)
        return ordenes

    def list(self, request, *args, **kwargs):
        params = request.query_params
        if not pide_paginacion(params, PARAMETROS_DE_BUSQUEDA):
            return super().list(request, *args, **kwargs)

        estado = opcion(params, "estado", Orden.Estado.values, "Ese estado no existe.")
        visibles = self.get_queryset()
        ordenes = buscar_por_palabras(visibles, params.get("buscar", ""), CAMPOS_DE_BUSQUEDA)
        if estado:
            ordenes = ordenes.filter(estado=estado)
        ordenes = filtrar_por_fecha(ordenes, params, "creado_en")
        if params.get("desde") or params.get("hasta"):
            # Rango de dias completos (ambos extremos incluidos) en hora de Bogota, para el dashboard.
            try:
                desde = date.fromisoformat(params.get("desde", ""))
                hasta = date.fromisoformat(params.get("hasta", ""))
            except ValueError:
                raise serializers.ValidationError({"desde": "Usa desde y hasta con formato AAAA-MM-DD."})
            local = timezone.get_current_timezone()
            ordenes = ordenes.filter(
                creado_en__gte=timezone.make_aware(datetime.combine(desde, time.min), local),
                creado_en__lt=timezone.make_aware(datetime.combine(hasta + timedelta(days=1), time.min), local),
            )

        pagado = Pago.objects.filter(orden=OuterRef("pk")).values("orden").annotate(s=Sum("monto")).values("s")
        ordenes = ordenes.annotate(
            total_pagado_anotado=Coalesce(Subquery(pagado), Value(Decimal("0")))
        ).order_by("-creado_en", "-id")
        return respuesta_paginada(
            ordenes,
            params,
            lambda pagina: self.get_serializer(pagina, many=True).data,
            anios=anios_de(visibles, "creado_en"),
        )


class AlertasVencimientoView(ListaPaginadaMixin, generics.ListAPIView):
    """Por urgencia y no por fecha de creacion, tambien al buscar y paginar."""

    serializer_class = OrdenAlertaSerializer
    # Antes de "Recibida" no hay fecha estimada; despues de "Lista" ya no hay que alertar.
    ESTADOS_CON_ALERTA = (
        Orden.Estado.RECIBIDA,
        Orden.Estado.CLASIFICADA,
        Orden.Estado.EN_PROCESO,
        Orden.Estado.CONTROL_CALIDAD,
        Orden.Estado.LISTA,
        Orden.Estado.CON_NOVEDAD,
    )

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "hoy": self.hoy}

    def get_queryset(self):
        # localdate usa TIME_ZONE (America/Bogota): "hoy" es el de la lavanderia, no el de UTC.
        self.hoy = timezone.localdate()
        limite = self.hoy + timedelta(days=getattr(settings, "ORDEN_DIAS_ALERTA", 2))
        ordenes = Orden.objects.filter(
            estado__in=self.ESTADOS_CON_ALERTA,
            fecha_estimada_entrega__isnull=False,
            fecha_estimada_entrega__lte=limite,
        )
        if self.request.user.rol == User.Rol.OPERARIO:
            ordenes = ordenes.filter(operario=self.request.user)
        # La fecha mas antigua primero: las mas retrasadas encabezan la lista.
        return ordenes.select_related("cliente").order_by("fecha_estimada_entrega", "creado_en", "id")

    def filtrar_lista(self, ordenes, params):
        return buscar_por_palabras(ordenes, params.get("buscar", ""), ("codigo", "cliente__nombre_completo"))


MENSAJE_CODIGO_NO_ENCONTRADO = "No encontramos una orden con ese codigo. Revisa el comprobante."


class ConsultaPublicaView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, codigo):
        orden = Orden.objects.select_related("calificacion").filter(codigo=codigo).first()
        if orden is None:
            raise NotFound(MENSAJE_CODIGO_NO_ENCONTRADO)
        return Response(ConsultaPublicaSerializer(orden).data)


MENSAJE_SIN_PEDIDOS = "No encontramos pedidos con esos datos. Revisa tu cédula y el correo que registraste."
ESTADOS_CERRADOS = (Orden.Estado.ENTREGADA, Orden.Estado.CANCELADA)


class ConsultaPorDocumentoThrottle(SimpleRateThrottle):
    """Por documento y no solo por IP: frena a quien prueba correos contra una misma cedula."""

    scope = "consulta-documento-cuenta"

    def get_cache_key(self, request, view):
        documento = normalizar_documento(request.data.get("documento", "")).lower()
        if not documento:
            return None
        return self.cache_format % {"scope": self.scope, "ident": documento}


def cliente_del_portal(datos):
    """El cliente cuya cedula y correo coinciden; None si no, sin distinguir cual fallo."""
    entrada = ConsultaPorDocumentoSerializer(data=datos)
    entrada.is_valid(raise_exception=True)
    cliente = Cliente.objects.filter(
        documento__iexact=normalizar_documento(entrada.validated_data["documento"])
    ).first()
    correo = entrada.validated_data["correo"].strip().lower()
    if cliente is None or not cliente.correo.strip() or cliente.correo.strip().lower() != correo:
        return None
    return cliente


def resumen_publico(orden):
    calificacion = calificacion_de(orden)
    return {
        "codigo": orden.codigo,
        "estado": orden.estado,
        "total": pesos(orden.valor_total),
        "prendas": prendas_agrupadas(orden.prendas.all()),
        "calificacion": {"estrellas": calificacion.estrellas} if calificacion else None,
    }


@method_decorator(csrf_protect, name="dispatch")
class ConsultaPorDocumentoView(APIView):
    """Publica: las ordenes del cliente que demuestra conocer su cedula y su correo.

    POST para que ni la cedula ni el correo queden en URLs ni en logs. Ante cualquier fallo
    responde el mismo 404: nadie debe poder averiguar que cedulas son clientes.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle, ConsultaPorDocumentoThrottle]
    throttle_scope = "consulta-documento"

    def post(self, request):
        cliente = cliente_del_portal(request.data)
        if cliente is None:
            raise NotFound(MENSAJE_SIN_PEDIDOS)

        ordenes = (
            cliente.ordenes.select_related("calificacion")
            .prefetch_related(
                Prefetch("prendas", Prenda.objects.filter(dano__isnull=True).select_related("tipo_prenda", "material")),
                "prendas__servicios__tarifa__servicio",
            )
            .order_by("-creado_en", "-id")
        )
        activas, historial = [], []
        for orden in ordenes:
            (historial if orden.estado in ESTADOS_CERRADOS else activas).append(resumen_publico(orden))
        return Response({"activas": activas, "historial": historial})


class OrdenDetailView(generics.RetrieveAPIView):
    serializer_class = OrdenSerializer
    permission_classes = [IsAuthenticated, OperarioSoloSusOrdenes]

    def get_queryset(self):
        return ordenes_con_detalle()


class BandejaOperarioView(generics.ListAPIView):
    serializer_class = OrdenBandejaSerializer
    permission_classes = [SoloOperario]
    ESTADOS_FUERA_DE_BANDEJA = ESTADOS_FUERA_DE_BANDEJA

    def get_queryset(self):
        # Una prenda danada o perdida ya no se procesa aunque la orden vuelva a proceso.
        por_procesar = Prenda.objects.filter(dano__isnull=True).select_related(
            "tipo_prenda", "material", "dano"
        ).prefetch_related("servicios__tarifa__servicio")
        return (
            Orden.objects.filter(operario=self.request.user)
            .exclude(estado__in=self.ESTADOS_FUERA_DE_BANDEJA)
            .prefetch_related(Prefetch("prendas", por_procesar), "historial")
            .order_by("fecha_estimada_entrega", "creado_en")
        )


def orden_para_editar(pk):
    # El bloqueo evita que dos recepcionistas recalculen el total a la vez.
    orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
    exigir_orden_editable(orden)
    return orden


def respuesta_orden(orden):
    return Response(
        OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data,
        status=status.HTTP_201_CREATED,
    )


class AgregarPrendaView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        entrada = PrendaEntradaSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        with operacion_sobre_orden():
            orden = orden_para_editar(pk)
            prenda = agregar_prenda(orden, entrada.validated_data, request.user)
            guardar_recalculo(orden, request.user)
            registrar_evento(
                orden,
                Evento.PRENDA_AGREGADA,
                request.user,
                f"{prenda}. Nuevo total ${orden.valor_total}",
            )
        return respuesta_orden(orden)


class AgregarServicioView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk, prenda_pk):
        with operacion_sobre_orden():
            orden = orden_para_editar(pk)
            prenda = get_object_or_404(Prenda, pk=prenda_pk, orden=orden)
            entrada = AgregarServicioSerializer(data=request.data, context={"prenda": prenda})
            entrada.is_valid(raise_exception=True)
            linea = agregar_servicio(prenda, entrada.validated_data["servicio"], request.user)
            guardar_recalculo(orden, request.user)
            registrar_evento(
                orden,
                Evento.SERVICIO_AGREGADO,
                request.user,
                f"{linea} (${linea.valor_aplicado}). Nuevo total ${orden.valor_total}",
            )
        return respuesta_orden(orden)


def reclasificar_cliente(cliente, usuario):
    """Actualiza la clasificacion por consumo y devuelve la nota para el historial."""
    anterior = cliente.clasificacion
    cliente.clasificacion = clasificacion_por_consumo(cliente)
    if cliente.clasificacion == anterior:
        return ""
    cliente.registrar_autoria(usuario)
    cliente.save(update_fields=["clasificacion", "actualizado_por", "actualizado_en"])
    return f". Cliente: {anterior} → {cliente.clasificacion}"


def acumular_puntos(cliente, valor, usuario):
    """Suma al saldo los puntos de la orden cerrada y devuelve la nota para el historial."""
    puntos = puntos_por_consumo(valor)
    if puntos == 0:
        return ""
    # F() suma en la base: dos entregas simultaneas del mismo cliente no se pisan.
    cliente.puntos = F("puntos") + puntos
    cliente.registrar_autoria(usuario)
    cliente.save(update_fields=["puntos", "actualizado_por", "actualizado_en"])
    cliente.refresh_from_db(fields=["puntos"])
    return f". Puntos: +{puntos} (saldo {cliente.puntos})"


def entregar_orden(orden, usuario, detalle):
    """Cierra la orden y devuelve lo pagado de mas si los descuentos bajaron el total."""
    saldo_a_favor = orden.saldo_a_favor()
    anterior = orden.estado
    # save() exige el pago completo (HU24) e indica el saldo si falta.
    orden.estado = Orden.Estado.ENTREGADA
    orden.fecha_entrega = timezone.now()
    orden.registrar_autoria(usuario)
    orden.save()
    registrar_evento(
        orden,
        Evento.ENTREGA,
        usuario,
        f"{anterior} → Entregada. {detalle}"
        + reclasificar_cliente(orden.cliente, usuario)
        + acumular_puntos(orden.cliente, orden.valor_total, usuario),
    )
    if saldo_a_favor > 0:
        # Los pagos no se tocan: la devolucion queda solo en el historial, como en HU13.
        registrar_evento(
            orden,
            Evento.DEVOLUCION,
            usuario,
            f"${saldo_a_favor} devueltos al cliente: lo pagado supera el total con "
            f"descuentos (${orden.valor_total})",
        )
    generar_comprobante(orden, Comprobante.Tipo.ENTREGA)


class ComprobantesOrdenView(generics.ListAPIView):
    """Los comprobantes de la orden (HU22), tal como se generaron."""

    serializer_class = ComprobanteSerializer
    permission_classes = [AdministradorORecepcionista]
    pagination_class = None

    def get_queryset(self):
        orden = get_object_or_404(Orden, pk=self.kwargs["pk"])
        return orden.comprobantes.all()


class RegistrarEntregaView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        entrada = EntregaSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            if orden.estado != Orden.Estado.LISTA:
                raise serializers.ValidationError(
                    {"estado": f'La orden esta "{orden.estado}"; solo se entrega desde "Lista para entrega".'}
                )
            novedades, danos = entrada.verificar_contra(orden)
            if danos:
                registrar_danos(orden, danos, request.user)
            if novedades:
                registrar_novedades(orden, novedades, Novedad.Origen.ENTREGA, request.user)
            else:
                verificadas = len(entrada.validated_data["prendas"])
                detalle = (
                    f"{verificadas} prendas verificadas, {len(danos)} con daño o pérdida"
                    if danos
                    else f"{verificadas} prendas verificadas, todas coinciden con lo solicitado"
                )
                entregar_orden(orden, request.user, detalle)
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


def puede_cambiar_estado(usuario, orden):
    if usuario.rol == User.Rol.ADMINISTRADOR:
        return True
    if orden.estado == Orden.Estado.RECIBIDA:
        return usuario.rol == User.Rol.RECEPCIONISTA
    return usuario.rol == User.Rol.OPERARIO and orden.operario_id == usuario.pk


class CambiarEstadoView(APIView):
    def post(self, request, pk):
        entrada = CambioEstadoSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        nuevo = entrada.validated_data["estado"]
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            if not puede_cambiar_estado(request.user, orden):
                raise PermissionDenied("No tienes permiso para cambiar el estado de esta orden.")
            anterior = orden.estado
            orden.cambiar_estado(nuevo)
            orden.registrar_autoria(request.user)
            orden.save()
            detalle = f"{anterior} → {nuevo}"
            if nuevo == Orden.Estado.EN_PROCESO and anterior == Orden.Estado.CONTROL_CALIDAD:
                detalle += f" (reproceso {orden.numero_reprocesos})"
            registrar_evento(orden, Evento.CAMBIO_ESTADO, request.user, detalle)
            if nuevo == Orden.Estado.LISTA:
                transaction.on_commit(lambda: avisar_orden_lista(orden))
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


def devolver_puntos_canjeados(orden, usuario):
    """Devuelve al cliente los puntos canjeados en una orden cancelada.

    Va dentro de la transaccion de la cancelacion. Devuelve la nota para el historial
    (vacia si la orden no tenia canje).
    """
    puntos = orden.puntos_canjeados
    if puntos == 0:
        return ""
    cliente = Cliente.objects.select_for_update().get(pk=orden.cliente_id)
    cliente.puntos += puntos
    cliente.registrar_autoria(usuario)
    cliente.save(update_fields=["puntos", "actualizado_por", "actualizado_en"])
    return f". Puntos devueltos al cliente: {puntos} (saldo {cliente.puntos})"


class CancelarOrdenView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        entrada = CancelacionSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        motivo = entrada.validated_data["motivo"]
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            anterior = orden.estado
            operario = orden.operario
            orden.cancelar(motivo)
            orden.registrar_autoria(request.user)
            orden.save()
            detalle = f"{anterior} → {orden.estado}. Motivo: {motivo}"
            if operario is not None:
                detalle += f". Sale de la bandeja de {nombre_usuario(operario)}"
            detalle += devolver_puntos_canjeados(orden, request.user)
            registrar_evento(orden, Evento.CANCELACION, request.user, detalle)
            # Los pagos no se tocan: la devolucion queda solo en el historial.
            pagado = orden.total_pagado()
            if pagado > 0:
                registrar_evento(
                    orden,
                    Evento.DEVOLUCION,
                    request.user,
                    f"${pagado} devueltos al cliente. Motivo: {motivo}",
                )
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


class CanjearPuntosView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        entrada = CanjePuntosSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        puntos = entrada.validated_data["puntos"]
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            if orden.estado not in ESTADOS_QUE_ADMITEN_LINEAS:
                raise serializers.ValidationError(
                    {
                        "estado": f'La orden esta "{orden.estado}": los puntos solo se canjean '
                        'antes de "En proceso".'
                    }
                )
            # Bloqueado: dos canjes simultaneos no pueden gastar el mismo saldo.
            cliente = Cliente.objects.select_for_update().get(pk=orden.cliente_id)
            if puntos > cliente.puntos:
                raise serializers.ValidationError(
                    {"puntos": f"El cliente solo tiene {cliente.puntos} puntos."}
                )
            monto = descuento_por_puntos(puntos)
            # Los puntos solo bajan lo que el cliente aun debe: con la orden pagada no hay que descontar
            # y el excedente tendria que devolverse en efectivo.
            pendiente = orden.saldo_pendiente()
            if pendiente <= 0:
                raise serializers.ValidationError(
                    {"puntos": "La orden ya esta pagada: los puntos se canjean solo sobre lo que falta por pagar."}
                )
            if monto > pendiente:
                maximo = int(pendiente / descuento_por_puntos(1))
                raise serializers.ValidationError(
                    {
                        "puntos": f"El descuento (${monto}) supera lo que falta por pagar "
                        f"(${pendiente}): canjea maximo {maximo} puntos."
                    }
                )
            cliente.puntos -= puntos
            cliente.registrar_autoria(request.user)
            cliente.save(update_fields=["puntos", "actualizado_por", "actualizado_en"])
            orden.descuento_puntos += monto
            orden.puntos_canjeados += puntos
            guardar_recalculo(orden, request.user)
            registrar_evento(
                orden,
                Evento.CANJE_PUNTOS,
                request.user,
                f"{puntos} puntos canjeados por ${monto}. Saldo del cliente: {cliente.puntos}. "
                f"Nuevo total ${orden.valor_total}",
            )
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


class AsignarOperarioView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            # Se valida con la orden bloqueada para leer el estado del operario
            # dentro de la misma transaccion que la asignacion.
            entrada = AsignacionSerializer(data=request.data)
            entrada.is_valid(raise_exception=True)
            tipo, detalle = asignar_operario(
                orden, entrada.validated_data["operario"], request.user
            )
            registrar_evento(orden, tipo, request.user, detalle)
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


def subconsulta_por_operario(queryset, agregado):
    """El agregado por operario como subconsulta, para anotar a todos en una sola consulta."""
    return Coalesce(
        Subquery(queryset.order_by().values("operario_id").annotate(valor=agregado).values("valor")[:1]),
        Value(0),
    )


class OperariosActivosView(generics.ListAPIView):
    """Los operarios activos con su carga. El recomendado es el de menos prendas entre los que estan en turno."""

    serializer_class = OperarioConCargaSerializer
    permission_classes = [AdministradorORecepcionista]

    def get_queryset(self):
        activas = Orden.objects.filter(operario=OuterRef("pk")).exclude(estado__in=ESTADOS_FUERA_DE_BANDEJA)
        prendas = Prenda.objects.filter(
            orden__operario=OuterRef("pk"), dano__isnull=True
        ).exclude(orden__estado__in=ESTADOS_FUERA_DE_BANDEJA).annotate(operario_id=F("orden__operario"))
        return (
            operarios_activos()
            .annotate(
                en_turno=esta_en_turno(),
                ordenes_activas=subconsulta_por_operario(activas, Count("pk")),
                prendas_activas=subconsulta_por_operario(prendas, Sum("cantidad")),
            )
            .order_by("first_name", "last_name", "username")
        )

    def list(self, request, *args, **kwargs):
        operarios = list(self.get_queryset())
        recomendado = min(
            (o for o in operarios if o.en_turno),
            key=lambda o: (o.prendas_activas, o.ordenes_activas, nombre_usuario(o).lower()),
            default=None,
        )
        contexto = {**self.get_serializer_context(), "recomendado": recomendado.pk if recomendado else None}
        return Response(self.get_serializer_class()(operarios, many=True, context=contexto).data)


def prendas_agrupadas(prendas):
    """Las prendas identicas en una linea, con la misma clave que frontend/app/ordenes/agrupar.ts."""
    grupos = {}
    for prenda in prendas:
        servicios = sorted(linea.tarifa.servicio.nombre for linea in prenda.servicios.all())
        clave = (
            prenda.tipo_prenda.nombre,
            prenda.material.nombre if prenda.material_id else None,
            prenda.talla,
            prenda.genero,
            prenda.color,
            prenda.estado_inicial,
            None if prenda.peso is None else float(prenda.peso),
            tuple(servicios),
        )
        grupo = grupos.setdefault(clave, {"cantidad": 0, "tipo_prenda": prenda.tipo_prenda.nombre, "servicios": servicios})
        grupo["cantidad"] += prenda.cantidad
    return list(grupos.values())


class OrdenesDeOperarioView(APIView):
    """Las ordenes activas de un operario, en el orden de su bandeja."""

    permission_classes = [AdministradorORecepcionista]

    def get(self, request, pk):
        operario = get_object_or_404(User, pk=pk, rol=User.Rol.OPERARIO)
        asignacion = HistorialOrden.objects.filter(
            orden=OuterRef("pk"), tipo_evento__in=(Evento.ASIGNACION, Evento.REASIGNACION)
        ).order_by("-fecha", "-id")
        por_procesar = Prenda.objects.filter(dano__isnull=True).select_related("tipo_prenda", "material")
        ordenes = (
            Orden.objects.filter(operario=operario)
            .exclude(estado__in=ESTADOS_FUERA_DE_BANDEJA)
            .select_related("cliente")
            .prefetch_related(Prefetch("prendas", por_procesar), "prendas__servicios__tarifa__servicio")
            # La ultima asignacion de una orden que hoy es suya es la que se la dio a el.
            .annotate(fecha_asignacion=Subquery(asignacion.values("fecha")[:1]))
            .order_by("fecha_estimada_entrega", "creado_en")
        )
        fecha = serializers.DateTimeField().to_representation
        return Response(
            [
                {
                    "id": orden.id,
                    "codigo": orden.codigo,
                    "fecha_asignacion": fecha(orden.fecha_asignacion) if orden.fecha_asignacion else None,
                    "cliente_nombre": orden.cliente.nombre_completo,
                    "estado": orden.estado,
                    "total_prendas": sum(prenda.cantidad for prenda in orden.prendas.all()),
                    "prendas": prendas_agrupadas(orden.prendas.all()),
                }
                for orden in ordenes
            ]
        )


class HistorialOrdenView(generics.ListAPIView):
    """Solo lectura: el historial no expone escritura por ningun metodo."""

    serializer_class = HistorialOrdenSerializer
    permission_classes = [AdministradorORecepcionista]

    def get_queryset(self):
        orden = get_object_or_404(Orden, pk=self.kwargs["pk"])
        return orden.historial.select_related("usuario")


class HistorialClienteView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def get(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        ordenes = cliente.ordenes.order_by("-creado_en", "-id")
        # Las canceladas se listan pero no son compra.
        total = ordenes.exclude(estado=Orden.Estado.CANCELADA).aggregate(
            total=Sum("valor_total")
        )["total"]
        return Response(
            {
                "cliente": {"id": cliente.pk, "nombre_completo": cliente.nombre_completo},
                "numero_ordenes": ordenes.count(),
                "total_comprado": serializers.DecimalField(
                    max_digits=12, decimal_places=2
                ).to_representation(total or 0),
                "ordenes": OrdenHistorialClienteSerializer(ordenes, many=True).data,
            }
        )


def exigir_acceso_a_la_orden(usuario, orden):
    if usuario.rol == User.Rol.OPERARIO and orden.operario_id != usuario.pk:
        raise PermissionDenied("La orden no esta asignada a este operario.")


class NovedadesOrdenView(APIView):
    ESTADOS_CON_PROCESO = (Orden.Estado.EN_PROCESO, Orden.Estado.CONTROL_CALIDAD)

    def get(self, request, pk):
        orden = get_object_or_404(Orden, pk=pk)
        exigir_acceso_a_la_orden(request.user, orden)
        novedades = orden.novedades.select_related(
            "prenda__tipo_prenda", "prenda__material", "creado_por", "decidida_por", "foto"
        )
        return Response(NovedadSerializer(novedades, many=True).data)

    def post(self, request, pk):
        if request.user.rol == User.Rol.RECEPCIONISTA:
            raise PermissionDenied(
                "Durante el proceso registran la novedad el operario asignado o el administrador."
            )
        exigir_acceso_a_la_orden(request.user, get_object_or_404(Orden, pk=pk))
        entrada = NovedadEntradaSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        datos = entrada.validated_data
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            if orden.estado not in self.ESTADOS_CON_PROCESO:
                raise serializers.ValidationError(
                    {
                        "estado": f'La orden esta "{orden.estado}"; la novedad se registra '
                        'con la orden "En proceso" o "Control de calidad".'
                    }
                )
            prenda = orden.prendas.filter(pk=datos["prenda"]).first()
            if prenda is None:
                raise serializers.ValidationError({"prenda": "La prenda no pertenece a la orden."})
            registrar_novedades(
                orden,
                [(prenda, datos["descripcion"], datos["foto"])],
                Novedad.Origen.PROCESO,
                request.user,
            )
        novedad = orden.novedades.select_related("creado_por", "decidida_por", "foto").last()
        return Response(NovedadSerializer(novedad).data, status=status.HTTP_201_CREATED)


class FotoNovedadView(APIView):
    def get(self, request, pk):
        foto = get_object_or_404(FotoNovedad.objects.select_related("novedad__orden"), novedad=pk)
        exigir_acceso_a_la_orden(request.user, foto.novedad.orden)
        return HttpResponse(base64.b64decode(foto.contenido), content_type=foto.tipo)


class OrdenesConNovedadView(generics.ListAPIView):
    serializer_class = OrdenConNovedadSerializer
    permission_classes = [AdministradorORecepcionista]

    def get_queryset(self):
        pendientes = Novedad.objects.pendientes().select_related(
            "prenda__tipo_prenda", "prenda__material", "creado_por", "decidida_por", "foto"
        )
        return (
            Orden.objects.filter(estado=Orden.Estado.CON_NOVEDAD)
            .select_related("cliente", "operario")
            .prefetch_related(Prefetch("novedades", pendientes, to_attr="novedades_pendientes"))
        )


ESTADOS_DE_NOVEDAD = ("pendiente", "resuelta")


class HistorialNovedadesView(APIView):
    """Todas las novedades, de la mas reciente a la mas antigua; siempre paginado."""

    permission_classes = [AdministradorORecepcionista]

    def get(self, request):
        params = request.query_params
        estado = opcion(params, "estado", ESTADOS_DE_NOVEDAD, "Usa pendiente o resuelta.")
        origen = opcion(params, "origen", Novedad.Origen.values, "Ese origen no existe.")
        decision = opcion(params, "decision", Novedad.Decision.values, "Esa decision no existe.")
        gravedad = opcion(params, "gravedad", Novedad.Gravedad.values, "Esa gravedad no existe.")

        # "Pendiente" es exactamente lo que muestra la bandeja: la regla vive en pendientes().
        novedades = Novedad.objects.annotate(
            pendiente=Exists(Novedad.objects.pendientes().filter(pk=OuterRef("pk"))),
            tiene_foto=Exists(FotoNovedad.objects.filter(novedad=OuterRef("pk"))),
        ).select_related("orden__cliente", "prenda__tipo_prenda", "prenda__material", "creado_por", "decidida_por")
        filtradas = buscar_por_palabras(
            novedades,
            params.get("buscar", ""),
            (
                "orden__codigo",
                "orden__cliente__nombre_completo",
                "orden__cliente__documento",
                "descripcion",
                "prenda__tipo_prenda__nombre",
            ),
        )
        if estado:
            filtradas = filtradas.filter(pendiente=estado == "pendiente")
        for campo, valor in (("origen", origen), ("decision", decision), ("gravedad", gravedad)):
            if valor:
                filtradas = filtradas.filter(**{campo: valor})
        filtradas = filtrar_por_fecha(filtradas, params, "creado_en").order_by("-creado_en", "-id")
        return respuesta_paginada(
            filtradas,
            params,
            lambda pagina: HistorialNovedadSerializer(pagina, many=True).data,
            anios=anios_de(Novedad.objects.all(), "creado_en"),
        )


class DecisionNovedadView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def post(self, request, pk):
        entrada = DecisionNovedadSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        datos = entrada.validated_data
        with operacion_sobre_orden():
            orden = get_object_or_404(Orden.objects.select_for_update(), pk=pk)
            registrar_decision(orden, datos, request.user)
            if datos["decision"] == Novedad.Decision.ENTREGAR_CON_DESCUENTO:
                entregar_orden(
                    orden, request.user, "El cliente acepta las prendas con novedad con descuento"
                )
        return Response(OrdenSerializer(ordenes_con_detalle().get(pk=orden.pk)).data)


ETIQUETAS_CONFIGURACION = {
    "porcentaje_leve": ("Leve", " %"),
    "porcentaje_moderada": ("Moderada", " %"),
    "porcentaje_notoria": ("Notoria", " %"),
    "porcentaje_reproceso": ("Reproceso", " %"),
    "monto_minimo": ("Monto minimo", ""),
    "tope_porcentaje": ("Tope", " %"),
}


class DescuentosNovedadView(APIView):
    permission_classes = [SoloAdministradorEscribe]

    def get(self, request):
        configuracion = ConfiguracionDescuentoNovedad.actual()
        return Response(ConfiguracionDescuentoNovedadSerializer(configuracion).data)

    def patch(self, request):
        with transaction.atomic():
            configuracion = ConfiguracionDescuentoNovedad.objects.select_for_update().get(
                pk=ConfiguracionDescuentoNovedad.actual().pk
            )
            entrada = ConfiguracionDescuentoNovedadSerializer(
                configuracion, data=request.data, partial=True
            )
            entrada.is_valid(raise_exception=True)
            cambios = []
            for campo, (etiqueta, unidad) in ETIQUETAS_CONFIGURACION.items():
                anterior, nuevo = getattr(configuracion, campo), entrada.validated_data.get(campo)
                if nuevo is not None and nuevo != anterior:
                    cambios.append(
                        f"{etiqueta}: {sin_ceros(anterior)}{unidad} → {sin_ceros(nuevo)}{unidad}"
                    )
            configuracion.registrar_autoria(request.user)
            entrada.save()
            if cambios:
                CambioConfiguracionDescuento.objects.create(
                    usuario=request.user, detalle="; ".join(cambios)
                )
        return Response(ConfiguracionDescuentoNovedadSerializer(configuracion).data)


class CambiosDescuentosNovedadView(APIView):
    permission_classes = [SoloAdministrador]

    def get(self, request):
        cambios = CambioConfiguracionDescuento.objects.select_related("usuario")
        return Response(
            [
                {"fecha": c.fecha, "usuario_nombre": nombre_usuario(c.usuario), "detalle": c.detalle}
                for c in cambios
            ]
        )


class DanosView(ListaPaginadaMixin, generics.ListAPIView):
    """`estado` solo no pagina y deja lo pendiente primero, como antes; con buscar, fecha, pagina
    o tamano responde paginado, del mas reciente al mas antiguo."""

    serializer_class = DanoPrendaSerializer
    permission_classes = [AdministradorORecepcionista]
    parametros_de_lista = (*PAGINACION, *FECHA)
    con_anios = "creado_en"

    def filtrar_lista(self, danos, params):
        opcion(params, "estado", DanoPrenda.Estado.values, "Ese estado no existe.")
        danos = buscar_por_palabras(
            danos,
            params.get("buscar", ""),
            (
                "orden__codigo",
                "orden__cliente__nombre_completo",
                "prenda__tipo_prenda__nombre",
                "operario__username",
                "operario__first_name",
                "operario__last_name",
            ),
        )
        return filtrar_por_fecha(danos, params, "creado_en").order_by("-creado_en", "-id")

    def get_queryset(self):
        danos = DanoPrenda.objects.select_related(
            "orden__cliente",
            "prenda__tipo_prenda",
            "prenda__material",
            "operario",
            "creado_por",
            "pagado_por",
            "foto",
        )
        estado = self.request.query_params.get("estado")
        if estado in DanoPrenda.Estado.values:
            danos = danos.filter(estado=estado)
        # Lo pendiente de pago primero: es lo que hay que atender.
        return danos.order_by("-estado", "-creado_en", "-id")


class PagoDanoView(APIView):
    permission_classes = [SoloAdministrador]

    def post(self, request, pk):
        entrada = PagoDanoSerializer(data=request.data)
        entrada.is_valid(raise_exception=True)
        with operacion_sobre_orden():
            dano = get_object_or_404(DanoPrenda.objects.select_for_update(), pk=pk)
            if dano.estado == DanoPrenda.Estado.PAGADO:
                raise serializers.ValidationError({"estado": "Este caso ya esta pagado."})
            dano.estado = DanoPrenda.Estado.PAGADO
            dano.pagado_por = request.user
            dano.pagado_en = timezone.now()
            dano.observacion_pago = entrada.validated_data["observacion"]
            dano.registrar_autoria(request.user)
            dano.save()
            registrar_evento(
                dano.orden,
                Evento.PAGO_DANO,
                request.user,
                f"${dano.valor_declarado} pagados al cliente por {dano.get_tipo_display().lower()} "
                f"de {dano.cantidad_afectada} de {dano.prenda}. {dano.observacion_pago}",
            )
        return Response(DanoPrendaSerializer(dano).data)


class FotoDanoView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def get(self, request, pk):
        foto = get_object_or_404(FotoDano, dano=pk)
        return HttpResponse(base64.b64decode(foto.contenido), content_type=foto.tipo)


class QuejaCreateView(generics.CreateAPIView):
    """Publica: el cliente no tiene cuenta en el sistema."""

    serializer_class = QuejaSerializer
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "pqrs"
