from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from core.listas import entero, opcion
from core.permissions import AdministradorORecepcionista, SoloAdministrador
from ordenes.models import Orden

from . import services
from .periodos import periodo_de

LIMITE_POR_DEFECTO = 10
LIMITE_MAXIMO = 50
TOPE_LISTA = 100


def limite_de(params):
    return min(entero(params, "limite", LIMITE_POR_DEFECTO), LIMITE_MAXIMO)


def periodo_para_caja(request):
    """El dia o el mes que pide quien lleva la caja; el rango queda para el administrador."""
    periodo = periodo_de(request.query_params)
    if request.user.rol == User.Rol.RECEPCIONISTA and periodo.tipo == "rango":
        raise PermissionDenied("Puedes consultar un dia o un mes, no un rango.")
    return periodo


class VentasView(APIView):
    """Hoy por defecto. La recepcionista consulta cualquier dia o mes; el rango es del administrador."""

    permission_classes = [AdministradorORecepcionista]

    def get(self, request):
        return Response(services.ventas(periodo_para_caja(request)))


class ServiciosYPrendasView(APIView):
    permission_classes = [SoloAdministrador]

    def get(self, request):
        periodo = periodo_de(request.query_params)
        return Response(services.servicios_y_prendas(periodo, limite_de(request.query_params)))


class ClientesFrecuentesView(APIView):
    permission_classes = [SoloAdministrador]

    def get(self, request):
        periodo = periodo_de(request.query_params)
        return Response(services.clientes_frecuentes(periodo, limite_de(request.query_params)))


class OrdenesPorEstadoView(APIView):
    permission_classes = [AdministradorORecepcionista]

    def get(self, request):
        return Response(services.ordenes_por_estado())


class OrdenesDelPeriodoView(APIView):
    """Las ordenes con movimiento en el dia o mes, cada una en la etapa donde quedo al cerrar."""

    permission_classes = [AdministradorORecepcionista]

    def get(self, request):
        params = request.query_params
        estado = opcion(params, "estado", Orden.Estado.values, "Ese estado no existe.")
        limite = min(entero(params, "limite", 5), TOPE_LISTA)
        return Response(
            services.ordenes_del_periodo(periodo_para_caja(request), estado, params.get("buscar", ""), limite)
        )


class FidelizacionView(APIView):
    permission_classes = [SoloAdministrador]

    def get(self, request):
        hoy = timezone.localdate()
        return Response(services.fidelizacion(periodo_de(request.query_params, hoy), hoy))


class CalificacionesView(APIView):
    permission_classes = [SoloAdministrador]

    def get(self, request):
        return Response(services.calificaciones(periodo_de(request.query_params)))
