import base64
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient, APITestCase
from rest_framework.throttling import SimpleRateThrottle

from catalogo.models import Material, NivelDificultad, Servicio, Tarifa, TipoPrenda, redondear_a_100
from clientes.models import Cliente
from core.pruebas import PruebasDeListaMixin
from fidelizacion.models import Promocion, ReglaDescuento
from pagos.models import Pago
from turnos.models import Turno

from .estimacion import calcular_fecha_estimada, horas_en_proceso, sumar_dias_habiles
from .historial import OperacionNoCompletada, operacion_sobre_orden, registrar_evento
from .models import (
    Comprobante,
    CambioConfiguracionDescuento,
    ConfiguracionDescuentoNovedad,
    DanoPrenda,
    FotoNovedad,
    HistorialOrden,
    Novedad,
    Orden,
    OrdenServicio,
    Prenda,
    Queja,
)

User = get_user_model()


class OrdenTests(TestCase):
    def setUp(self):
        self.recepcionista = User.objects.create_user(
            username="recepcion", password="x", rol=User.Rol.RECEPCIONISTA
        )
        self.cliente = Cliente.objects.create(
            documento="1090123456", nombre_completo="Ana Gomez", telefono="3001112233"
        )
        self.camisa = TipoPrenda.objects.create(nombre="Camisa")
        self.lavado = Servicio.objects.create(nombre="Lavado")
        self.planchado = Servicio.objects.create(nombre="Planchado")
        self.tarifa_lavado = self.crear_tarifa(self.lavado, "8000")
        self.tarifa_planchado = self.crear_tarifa(self.planchado, "4000")
        self.orden = Orden.objects.create(
            codigo="ORD-0001",
            cliente=self.cliente,
            recepcionista=self.recepcionista,
        )

    def crear_tarifa(self, servicio, valor):
        return Tarifa.objects.create(
            tipo_prenda=self.camisa,
            servicio=servicio,
            valor_base=Decimal(valor),
            precio_por_kilo=Decimal("0"),
            plazo_entrega_dias=2,
            vigente_desde=date(2026, 1, 1),
        )

    def crear_prenda(self):
        return Prenda.objects.create(orden=self.orden, tipo_prenda=self.camisa)

    def test_el_codigo_de_la_orden_es_unico(self):
        with self.assertRaises(IntegrityError):
            Orden.objects.create(
                codigo="ORD-0001",
                cliente=self.cliente,
                recepcionista=self.recepcionista,
            )

    def test_la_orden_nace_en_espera_sin_operario_y_sin_pagar(self):
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)
        self.assertEqual(self.orden.estado_pago, Orden.EstadoPago.PENDIENTE)
        self.assertIsNone(self.orden.operario)

    def test_una_prenda_admite_varios_servicios(self):
        prenda = self.crear_prenda()
        OrdenServicio.objects.create(
            prenda=prenda, tarifa=self.tarifa_lavado, valor_aplicado=Decimal("8000")
        )
        OrdenServicio.objects.create(
            prenda=prenda, tarifa=self.tarifa_planchado, valor_aplicado=Decimal("4000")
        )

        self.assertEqual(prenda.servicios.count(), 2)

    def test_no_repite_el_mismo_servicio_en_una_prenda(self):
        prenda = self.crear_prenda()
        OrdenServicio.objects.create(
            prenda=prenda, tarifa=self.tarifa_lavado, valor_aplicado=Decimal("8000")
        )
        with self.assertRaises(IntegrityError):
            OrdenServicio.objects.create(
                prenda=prenda, tarifa=self.tarifa_lavado, valor_aplicado=Decimal("8000")
            )

    def test_cambiar_la_tarifa_no_altera_lo_ya_cobrado(self):
        prenda = self.crear_prenda()
        servicio = OrdenServicio.objects.create(
            prenda=prenda, tarifa=self.tarifa_lavado, valor_aplicado=Decimal("8000")
        )

        self.tarifa_lavado.valor = Decimal("12000")
        self.tarifa_lavado.save()
        servicio.refresh_from_db()

        self.assertEqual(servicio.valor_aplicado, Decimal("8000"))

    def test_no_se_puede_borrar_un_cliente_con_ordenes(self):
        with self.assertRaises(ProtectedError):
            self.cliente.delete()

    def test_no_se_puede_borrar_una_tarifa_ya_cobrada(self):
        OrdenServicio.objects.create(
            prenda=self.crear_prenda(),
            tarifa=self.tarifa_lavado,
            valor_aplicado=Decimal("8000"),
        )
        with self.assertRaises(ProtectedError):
            self.tarifa_lavado.delete()

    def test_borrar_la_orden_borra_sus_prendas_y_sus_servicios(self):
        prenda = self.crear_prenda()
        OrdenServicio.objects.create(
            prenda=prenda, tarifa=self.tarifa_lavado, valor_aplicado=Decimal("8000")
        )

        self.orden.delete()

        self.assertEqual(Prenda.objects.count(), 0)
        self.assertEqual(OrdenServicio.objects.count(), 0)

    def test_rechaza_una_prenda_con_cantidad_cero(self):
        with self.assertRaises(IntegrityError):
            Prenda.objects.create(
                orden=self.orden, tipo_prenda=self.camisa, cantidad=0
            )

    def test_desactivar_al_operario_no_borra_la_orden(self):
        operario = User.objects.create_user(
            username="op", password="x", rol=User.Rol.OPERARIO
        )
        self.orden.abono_alcanzado_en = date(2026, 1, 1)
        self.orden.operario = operario
        self.orden.save()

        operario.delete()
        self.orden.refresh_from_db()

        self.assertIsNone(self.orden.operario)
        self.assertEqual(Orden.objects.count(), 1)


Evento = HistorialOrden.TipoEvento


def crear_orden(codigo="ORD-0100"):
    recepcionista, _ = User.objects.get_or_create(
        username="recepcion", defaults={"rol": User.Rol.RECEPCIONISTA}
    )
    cliente, _ = Cliente.objects.get_or_create(
        documento="1090123456",
        defaults={"nombre_completo": "Ana Gomez", "telefono": "3001112233"},
    )
    return Orden.objects.create(codigo=codigo, cliente=cliente, recepcionista=recepcionista)


def abrir_turno(*operarios):
    """Desde HU10 solo se asigna a operarios en turno, y sin turno el operario no usa la API."""
    for operario in operarios:
        Turno.objects.create(operario=operario, inicio=timezone.now())


class RegistrarEventoTests(TestCase):
    def test_rechaza_un_tipo_de_evento_desconocido(self):
        orden = crear_orden()
        with self.assertRaises(ValueError):
            registrar_evento(orden, "borrado", orden.recepcionista)

    def test_si_falla_el_registro_no_se_aplica_el_cambio_ni_el_historial(self):
        orden = crear_orden()
        with (
            mock.patch.object(
                HistorialOrden.objects, "create", side_effect=OperationalError("sin conexion")
            ),
            self.assertLogs("ordenes.historial", level="ERROR") as logs,
            self.assertRaises(OperacionNoCompletada) as error,
        ):
            with operacion_sobre_orden():
                orden.estado = Orden.Estado.CLASIFICADA
                orden.save()
                registrar_evento(orden, Evento.CAMBIO_ESTADO, orden.recepcionista)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, Orden.Estado.EN_ESPERA)
        self.assertFalse(HistorialOrden.objects.exists())
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.assertNotIn("sin conexion", str(error.exception.detail))


class RegistrarEventoFueraDeTransaccionTests(TransactionTestCase):
    def test_exige_estar_dentro_de_la_transaccion_del_cambio(self):
        orden = crear_orden()
        with self.assertRaises(RuntimeError):
            registrar_evento(orden, Evento.CREACION, orden.recepcionista)


class InmutabilidadHistorialTests(TestCase):
    def setUp(self):
        self.orden = crear_orden()
        self.evento = registrar_evento(
            self.orden, Evento.CREACION, self.orden.recepcionista, "original"
        )

    def test_no_se_puede_editar_un_registro(self):
        self.evento.detalle = "alterado"
        with self.assertRaises(PermissionDenied):
            self.evento.save()
        with self.assertRaises(PermissionDenied):
            HistorialOrden.objects.update(detalle="alterado")
        copia = HistorialOrden(pk=self.evento.pk, orden=self.orden, tipo_evento=Evento.PAGO)
        with self.assertRaises(IntegrityError), transaction.atomic():
            copia.save()

        self.assertEqual(HistorialOrden.objects.get().detalle, "original")

    def test_no_se_puede_borrar_un_registro(self):
        with self.assertRaises(PermissionDenied):
            self.evento.delete()
        with self.assertRaises(PermissionDenied):
            self.orden.historial.all().delete()

        self.assertTrue(HistorialOrden.objects.exists())


class HistorialOrdenApiTests(APITestCase):
    def setUp(self):
        self.orden = crear_orden()
        self.recepcionista = self.orden.recepcionista
        self.admin = User.objects.create_user(
            username="admin", password="x", rol=User.Rol.ADMINISTRADOR
        )
        registrar_evento(self.orden, Evento.CREACION, self.recepcionista, "creada")
        registrar_evento(self.orden, Evento.ASIGNACION, self.admin, "operario1")
        registrar_evento(crear_orden(codigo="ORD-0200"), Evento.CREACION, self.recepcionista)
        self.url = f"/api/ordenes/{self.orden.pk}/historial"

    def test_el_administrador_ve_el_historial_de_la_orden_en_orden_cronologico(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(e["tipo_evento"], e["usuario_nombre"], e["detalle"]) for e in response.json()],
            [(Evento.CREACION, "recepcion", "creada"), (Evento.ASIGNACION, "admin", "operario1")],
        )
        self.assertTrue(all(e["fecha"] for e in response.json()))

    def test_la_recepcionista_consulta_y_el_operario_no(self):
        self.client.force_login(self.recepcionista)
        self.assertEqual(self.client.get(self.url).status_code, 200)

        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_login(operario)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_una_orden_inexistente_responde_404(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/api/ordenes/9999/historial").status_code, 404)

    def test_la_api_no_permite_escribir_el_historial(self):
        self.client.force_login(self.admin)
        for metodo in ("post", "put", "patch", "delete"):
            response = getattr(self.client, metodo)(self.url, {"detalle": "x"}, format="json")
            self.assertEqual(response.status_code, 405, metodo)

        self.assertEqual(self.orden.historial.count(), 2)


# El manifiesto de WhiteNoise solo existe tras collectstatic; el admin lo necesita para renderizar.
@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
)
class HistorialDesdeAdminTests(TestCase):
    def setUp(self):
        self.superusuario = User.objects.create_superuser(
            username="root", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.client.force_login(self.superusuario)
        self.orden = crear_orden()
        # Con el abono ya registrado, para poder asignarla (HU23).
        Orden.objects.filter(pk=self.orden.pk).update(
            estado=Orden.Estado.RECIBIDA, abono_alcanzado_en=date(2026, 10, 1)
        )

    def guardar(self, url, **cambios):
        response = self.client.get(url)
        formularios = [response.context["adminform"].form]
        for inline in response.context["inline_admin_formsets"]:
            formularios.append(inline.formset.management_form)
            formularios.extend(inline.formset.forms)
        datos = {
            campo.html_name: campo.value()
            for formulario in formularios
            for campo in formulario
            if campo.value() is not None
        }
        datos.update(cambios)
        self.assertEqual(self.client.post(url, datos).status_code, 302)

    def editar_orden(self, **cambios):
        self.guardar(f"/admin/ordenes/orden/{self.orden.pk}/change/", **cambios)

    def test_los_cambios_de_la_orden_quedan_en_el_historial(self):
        operario1 = User.objects.create_user(username="operario1", rol=User.Rol.OPERARIO)
        operario2 = User.objects.create_user(username="operario2", rol=User.Rol.OPERARIO)

        self.editar_orden(operario=operario1.pk)
        self.editar_orden(operario=operario2.pk)
        self.editar_orden(estado=Orden.Estado.ENTREGADA)

        self.assertEqual(
            list(self.orden.historial.values_list("tipo_evento", "detalle")),
            [
                (Evento.ASIGNACION, "sin operario → operario1"),
                (Evento.REASIGNACION, "operario1 → operario2"),
                (Evento.ENTREGA, "Recibida → Entregada"),
            ],
        )
        self.assertTrue(all(e.usuario == self.superusuario for e in self.orden.historial.all()))

    def test_agregar_prenda_y_servicio_quedan_en_el_historial(self):
        camisa = TipoPrenda.objects.create(nombre="Camisa")
        tarifa = Tarifa.objects.create(
            tipo_prenda=camisa,
            servicio=Servicio.objects.create(nombre="Lavado"),
            valor_base=Decimal("8000"),
            precio_por_kilo=Decimal("0"),
            plazo_entrega_dias=2,
            vigente_desde=date(2026, 1, 1),
        )
        self.editar_orden(
            **{"prendas-TOTAL_FORMS": "1", "prendas-0-tipo_prenda": camisa.pk, "prendas-0-cantidad": "2"}
        )
        prenda = self.orden.prendas.get()
        self.guardar(
            f"/admin/ordenes/prenda/{prenda.pk}/change/",
            **{"servicios-TOTAL_FORMS": "1", "servicios-0-tarifa": tarifa.pk, "servicios-0-valor_aplicado": "8000"},
        )

        self.assertEqual(
            list(self.orden.historial.values_list("tipo_evento", flat=True)),
            [Evento.PRENDA_AGREGADA, Evento.SERVICIO_AGREGADO],
        )

    def test_el_admin_no_permite_editar_ni_borrar_registros(self):
        evento = registrar_evento(self.orden, Evento.CREACION, self.superusuario, "original")
        base = f"/admin/ordenes/historialorden/{evento.pk}"

        self.assertEqual(self.client.post(f"{base}/change/", {"detalle": "x"}).status_code, 403)
        self.assertEqual(self.client.post(f"{base}/delete/", {"post": "yes"}).status_code, 403)
        evento.refresh_from_db()
        self.assertEqual(evento.detalle, "original")


class CatalogoDePruebaMixin:
    def crear_catalogo(self):
        self.recepcionista = User.objects.create_user(
            username="recepcion", password="x", rol=User.Rol.RECEPCIONISTA
        )
        self.cliente = Cliente.objects.create(
            documento="1090123456", nombre_completo="Ana Gomez", telefono="3001112233"
        )
        self.camisa = TipoPrenda.objects.create(nombre="Camisa")
        self.pantalon = TipoPrenda.objects.create(nombre="Pantalon")
        self.facil = NivelDificultad.objects.create(nombre="Facil", factor=Decimal("1.00"))
        self.dificil = NivelDificultad.objects.create(nombre="Dificil", factor=Decimal("1.60"))
        self.algodon = Material.objects.create(nombre="Algodon", nivel_dificultad=self.facil)
        self.jean = Material.objects.create(nombre="Jean", nivel_dificultad=self.facil)
        self.lavado = Servicio.objects.create(nombre="Lavado")
        self.planchado = Servicio.objects.create(nombre="Planchado")
        self.tarifa(self.camisa, self.lavado, "0", "4000")
        self.tarifa(self.camisa, self.planchado, "6000")

    def tarifa(self, tipo_prenda, servicio, base, por_kilo="0", **vigencia):
        vigencia.setdefault("vigente_desde", date(2020, 1, 1))
        return Tarifa.objects.create(
            tipo_prenda=tipo_prenda,
            servicio=servicio,
            valor_base=Decimal(base),
            precio_por_kilo=Decimal(por_kilo),
            plazo_entrega_dias=1,
            **vigencia,
        )

    def prenda(self, *servicios, tipo=None, **extra):
        datos = {
            "tipo_prenda": (tipo or self.camisa).pk,
            "material": self.algodon.pk,
            "cantidad": 1,
            "peso": "2.5",
            "servicios": [s.pk for s in servicios],
        }
        datos.update(extra)
        return datos

    def registrar(self, *prendas):
        return self.client.post(
            "/api/ordenes",
            {"cliente": self.cliente.pk, "prendas": list(prendas)},
            format="json",
        )


class RegistrarOrdenApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)

    def test_registra_la_orden_en_espera_con_valor_abono_e_historial(self):
        response = self.registrar(self.prenda(self.lavado, self.planchado, color="azul"))

        self.assertEqual(response.status_code, 201, response.json())
        datos = response.json()
        self.assertTrue(datos["codigo"].startswith("SW-"))
        self.assertEqual(datos["estado"], Orden.Estado.EN_ESPERA)
        self.assertEqual(datos["estado_pago"], Orden.EstadoPago.PENDIENTE)
        # Lavado: 4000 por kilo x 2,5 kg. Planchado: 6000 por prenda.
        self.assertEqual(Decimal(datos["valor_total"]), Decimal("16000"))
        self.assertEqual(Decimal(datos["abono_requerido"]), Decimal("4800"))
        self.assertIsNone(datos["fecha_estimada_entrega"])
        self.assertEqual(datos["detalle_prendas"][0]["color"], "azul")
        orden = Orden.objects.get()
        self.assertEqual(
            list(orden.historial.values_list("tipo_evento", flat=True)), [Evento.CREACION]
        )

    def test_el_abono_requerido_se_redondea_hacia_arriba(self):
        self.tarifa(self.pantalon, self.planchado, "3335")
        ReglaDescuento.objects.create(
            nombre="Cinco",
            tipo=ReglaDescuento.Tipo.PORCENTAJE,
            valor=Decimal("5"),
            vigente_desde=date(2020, 1, 1),
        )

        datos = self.registrar(self.prenda(self.planchado, tipo=self.pantalon)).json()

        # 3335 se redondea a 3300; con 5 % de descuento el total es 3135 y el
        # 30 % (940,5) sube a 941.
        self.assertEqual(Decimal(datos["subtotal"]), Decimal("3300"))
        self.assertEqual(Decimal(datos["valor_total"]), Decimal("3135"))
        self.assertEqual(Decimal(datos["abono_requerido"]), Decimal("941"))

    def test_rechaza_una_orden_sin_prendas(self):
        for cuerpo in ({"cliente": self.cliente.pk, "prendas": []}, {"cliente": self.cliente.pk}):
            response = self.client.post("/api/ordenes", cuerpo, format="json")

            self.assertEqual(response.status_code, 400)
            self.assertIn("al menos una prenda", str(response.json()["prendas"]))
        self.assertFalse(Orden.objects.exists())

    def test_rechaza_una_prenda_sin_servicios(self):
        response = self.registrar(self.prenda())

        self.assertEqual(response.status_code, 400)

    def test_rechaza_una_combinacion_sin_tarifa_vigente(self):
        self.tarifa(
            self.pantalon,
            self.lavado,
            "0",
            "5000",
            vigente_hasta=date(2021, 1, 1),
        )

        response = self.registrar(self.prenda(self.lavado, tipo=self.pantalon))

        self.assertEqual(response.status_code, 400)
        self.assertIn("No hay tarifa vigente", str(response.json()))
        self.assertFalse(Orden.objects.exists())

    def test_el_peso_es_obligatorio_y_mayor_que_cero_sin_importar_el_servicio(self):
        for peso in (None, "0", "-1"):
            for servicio in (self.lavado, self.planchado):
                with self.subTest(peso=peso, servicio=servicio.nombre):
                    response = self.registrar(self.prenda(servicio, peso=peso))

                    self.assertEqual(response.status_code, 400)
                    self.assertIn("peso", str(response.json()))
        sin_campo = self.prenda(self.planchado)
        del sin_campo["peso"]
        self.assertEqual(self.registrar(sin_campo).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_aplica_solo_la_regla_de_descuento_que_mas_descuenta(self):
        self.tarifa(self.pantalon, self.planchado, "27000")
        regla = {"activa": True, "vigente_desde": date(2020, 1, 1)}
        ReglaDescuento.objects.create(nombre="10%", tipo="porcentaje", valor=10, **regla)
        ReglaDescuento.objects.create(nombre="Fijo", tipo="monto_fijo", valor=1000, **regla)

        response = self.registrar(self.prenda(self.planchado, tipo=self.pantalon, cantidad=1))

        self.assertEqual(Decimal(response.json()["descuento"]), Decimal("2700"))
        self.assertEqual(Decimal(response.json()["valor_total"]), Decimal("24300"))

    def test_una_promocion_vigente_del_segmento_del_cliente_descuenta_en_la_orden(self):
        self.tarifa(self.pantalon, self.planchado, "27000")
        hoy = timezone.localdate()
        ReglaDescuento.objects.create(
            nombre="5%", tipo="porcentaje", valor=5, vigente_desde=date(2020, 1, 1)
        )
        promocion = Promocion.objects.create(
            nombre="20%", tipo="porcentaje", valor=20,
            vigente_desde=hoy, vigente_hasta=hoy,
        )
        promocion.segmentos.create(clasificacion=self.cliente.clasificacion)

        response = self.registrar(self.prenda(self.planchado, tipo=self.pantalon, cantidad=1))

        self.assertEqual(Decimal(response.json()["descuento"]), Decimal("5400"))

    def test_una_promocion_de_otro_segmento_no_descuenta_en_la_orden(self):
        self.tarifa(self.pantalon, self.planchado, "27000")
        hoy = timezone.localdate()
        promocion = Promocion.objects.create(
            nombre="Solo VIP", tipo="porcentaje", valor=20,
            vigente_desde=hoy, vigente_hasta=hoy,
        )
        promocion.segmentos.create(clasificacion=Cliente.Clasificacion.VIP)

        response = self.registrar(self.prenda(self.planchado, tipo=self.pantalon, cantidad=1))

        self.assertEqual(Decimal(response.json()["descuento"]), Decimal("0"))

    def test_sin_regla_aplicable_el_descuento_es_cero(self):
        ReglaDescuento.objects.create(
            nombre="Inactiva", tipo="porcentaje", valor=50, activa=False,
            vigente_desde=date(2020, 1, 1),
        )
        ReglaDescuento.objects.create(
            nombre="Vencida", tipo="porcentaje", valor=50,
            vigente_desde=date(2020, 1, 1), vigente_hasta=date(2021, 1, 1),
        )
        ReglaDescuento.objects.create(
            nombre="Solo VIP", tipo="porcentaje", valor=50,
            clasificacion_cliente=Cliente.Clasificacion.VIP, vigente_desde=date(2020, 1, 1),
        )

        response = self.registrar(self.prenda(self.planchado))

        self.assertEqual(Decimal(response.json()["descuento"]), Decimal("0"))
        self.assertEqual(Decimal(response.json()["valor_total"]), Decimal("6000"))

    def test_el_operario_no_registra_ordenes(self):
        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_authenticate(operario)

        self.assertEqual(self.registrar(self.prenda(self.planchado)).status_code, 403)

    def test_si_una_prenda_es_invalida_no_se_guarda_nada(self):
        response = self.registrar(
            self.prenda(self.planchado), self.prenda(self.lavado, tipo=self.pantalon)
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Orden.objects.exists())
        self.assertFalse(Prenda.objects.exists())

    def test_cambiar_la_tarifa_despues_no_altera_la_orden(self):
        self.registrar(self.prenda(self.planchado))
        Tarifa.objects.filter(servicio=self.planchado).update(valor_base=Decimal("9999"))

        self.assertEqual(Orden.objects.get().valor_total, Decimal("6000"))


class AgregarLineasApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        self.registrar(self.prenda(self.planchado))
        self.orden = Orden.objects.get()

    def agregar_prenda(self, *servicios, **extra):
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/prendas", self.prenda(*servicios, **extra), format="json"
        )

    def agregar_servicio(self, servicio):
        prenda = self.orden.prendas.first()
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/prendas/{prenda.pk}/servicios",
            {"servicio": servicio.pk},
            format="json",
        )

    def test_agregar_una_prenda_recalcula_total_y_abono(self):
        response = self.agregar_prenda(self.lavado)

        self.assertEqual(response.status_code, 201, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.valor_total, Decimal("16000"))
        self.assertEqual(self.orden.abono_requerido, Decimal("4800"))
        self.assertEqual(self.orden.historial.last().tipo_evento, Evento.PRENDA_AGREGADA)

    def test_agregar_un_servicio_a_una_prenda_recalcula_y_queda_en_el_historial(self):
        response = self.agregar_servicio(self.lavado)

        self.assertEqual(response.status_code, 201, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.valor_total, Decimal("16000"))
        self.assertEqual(self.orden.historial.last().tipo_evento, Evento.SERVICIO_AGREGADO)

    def test_no_repite_un_servicio_en_la_misma_prenda(self):
        self.assertEqual(self.agregar_servicio(self.planchado).status_code, 400)

    def test_con_el_abono_ya_alcanzado_no_se_pide_otro_y_se_recalcula_la_fecha(self):
        Orden.objects.filter(pk=self.orden.pk).update(
            estado=Orden.Estado.RECIBIDA,
            abono_alcanzado_en=date(2026, 10, 9),
            abono_requerido=Decimal("1800"),
        )

        self.agregar_servicio(self.lavado)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.valor_total, Decimal("16000"))
        self.assertEqual(self.orden.abono_requerido, Decimal("1800"))
        # Recibida con una prenda: 12 h + 24 h + 12 h = 2 dias habiles desde hoy.
        self.assertEqual(
            self.orden.fecha_estimada_entrega, sumar_dias_habiles(timezone.localdate(), 2)
        )

    def test_desde_en_proceso_no_se_agregan_prendas_ni_servicios(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.EN_PROCESO)

        self.assertEqual(self.agregar_prenda(self.planchado).status_code, 400)
        self.assertEqual(self.agregar_servicio(self.lavado).status_code, 400)
        self.assertEqual(self.orden.prendas.count(), 1)


class AbonoAntesDeAsignarTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # 16000 de valor total; abono minimo 4800.
        self.registrar(self.prenda(self.lavado, self.planchado))
        self.orden = Orden.objects.get()
        self.operario = User.objects.create_user(
            username="op", password="x", rol=User.Rol.OPERARIO
        )

    def pagar(self, monto):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )
        self.orden.refresh_from_db()

    def asignar(self):
        with operacion_sobre_orden():
            orden = Orden.objects.select_for_update().get(pk=self.orden.pk)
            orden.operario = self.operario
            orden.save()

    def test_con_el_abono_minimo_la_orden_se_puede_asignar(self):
        self.pagar("4800")

        self.asignar()

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.operario)

    def test_sin_abono_no_se_asigna_e_indica_el_abono_requerido(self):
        self.pagar("1000")

        with self.assertRaises(ValidationError) as error:
            self.asignar()

        self.assertIn("$4800", str(error.exception.detail))
        self.assertIn("faltan $3800", str(error.exception.detail))
        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)

    def test_una_orden_nueva_queda_en_espera_y_no_se_puede_asignar(self):
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)
        self.assertFalse(self.orden.tiene_abono())
        with self.assertRaises(ValidationError):
            self.asignar()

    def test_al_registrar_el_abono_la_orden_pasa_a_recibida_y_se_puede_asignar(self):
        self.pagar("2000")
        self.pagar("2800")

        self.assertEqual(self.orden.estado, Orden.Estado.RECIBIDA)
        self.asignar()

    def test_un_abono_insuficiente_queda_parcial_y_la_orden_sigue_en_espera(self):
        self.pagar("4799")

        self.assertEqual(self.orden.estado_pago, Orden.EstadoPago.PARCIAL)
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)
        with self.assertRaises(ValidationError):
            self.asignar()

    def test_si_sube_el_total_despues_del_abono_no_se_vuelve_a_exigir(self):
        self.pagar("4800")
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/prendas", self.prenda(self.lavado), format="json"
        )
        self.orden.refresh_from_db()

        self.assertEqual(self.orden.valor_total, Decimal("26000"))
        self.assertEqual(self.orden.estado, Orden.Estado.RECIBIDA)
        self.assertTrue(self.orden.tiene_abono())
        self.asignar()

    def test_ningun_camino_guarda_una_orden_asignada_sin_abono(self):
        self.orden.operario = self.operario
        with self.assertRaises(DjangoValidationError):
            self.orden.save()
        with self.assertRaises(DjangoValidationError):
            self.orden.full_clean()

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        }
    )
    def test_el_admin_muestra_el_error_y_no_asigna(self):
        admin = User.objects.create_superuser(
            username="root", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.client.force_login(admin)
        url = f"/admin/ordenes/orden/{self.orden.pk}/change/"
        formulario = self.client.get(url).context["adminform"].form
        datos = {c.html_name: c.value() for c in formulario if c.value() is not None}
        datos.update(
            {
                "operario": self.operario.pk,
                "prendas-TOTAL_FORMS": "0",
                "prendas-INITIAL_FORMS": "0",
                "historial-TOTAL_FORMS": "0",
                "historial-INITIAL_FORMS": "0",
            }
        )

        response = self.client.post(url, datos)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "abono minimo de $4800")
        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)


class EntregaExigePagoCompletoTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # 16000 de valor total.
        self.registrar(self.prenda(self.lavado, self.planchado))
        self.orden = Orden.objects.get()

    def pagar(self, monto):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )

    def entregar(self):
        with operacion_sobre_orden():
            orden = Orden.objects.select_for_update().get(pk=self.orden.pk)
            orden.estado = Orden.Estado.ENTREGADA
            orden.save()

    def preparar_para_entrega(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

    def test_con_el_pago_completo_la_orden_se_entrega(self):
        self.pagar("16000")
        self.preparar_para_entrega()

        self.entregar()

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.ENTREGADA)

    def test_con_pago_incompleto_se_bloquea_e_indica_el_saldo(self):
        self.pagar("10000")
        self.preparar_para_entrega()

        with self.assertRaises(ValidationError) as error:
            self.entregar()

        self.assertIn("saldo pendiente $6000", str(error.exception.detail))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)

    def test_el_bloqueo_aplica_tambien_al_administrador_y_fuera_de_la_api(self):
        self.preparar_para_entrega()
        self.orden.refresh_from_db()
        self.orden.estado = Orden.Estado.ENTREGADA

        with self.assertRaises(DjangoValidationError):
            self.orden.full_clean()
        with self.assertRaises(DjangoValidationError):
            self.orden.save()

    def test_nadie_deja_el_estado_de_pago_en_pagada_sin_pago_completo(self):
        self.pagar("10000")
        self.orden.refresh_from_db()

        self.orden.estado_pago = Orden.EstadoPago.PAGADA
        self.orden.save()
        respuesta = self.client.patch(
            f"/api/ordenes/{self.orden.pk}", {"estado_pago": "Pagada"}, format="json"
        )

        self.assertEqual(respuesta.status_code, 405)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado_pago, Orden.EstadoPago.PARCIAL)

    def test_si_sube_el_total_tras_el_abono_hay_que_pagar_la_diferencia_para_entregar(self):
        self.pagar("16000")
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/prendas", self.prenda(self.planchado), format="json"
        )
        self.preparar_para_entrega()

        with self.assertRaises(ValidationError) as error:
            self.entregar()
        self.assertIn("saldo pendiente $6000", str(error.exception.detail))

        self.pagar("6000")
        self.entregar()

    def test_si_falla_la_base_no_se_aplica_ningun_cambio(self):
        self.pagar("16000")
        self.preparar_para_entrega()

        with (
            mock.patch.object(Orden, "save", side_effect=OperationalError("sin conexion")),
            self.assertLogs("ordenes.historial", level="ERROR"),
            self.assertRaises(OperacionNoCompletada),
        ):
            self.entregar()

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)


class RegistrarEntregaApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # Dos prendas: 6000 + 10000 = 16000.
        self.registrar(self.prenda(self.planchado), self.prenda(self.lavado, color="rojo"))
        self.orden = Orden.objects.get()
        self.camisa_1, self.camisa_2 = self.orden.prendas.all()
        self.url = f"/api/ordenes/{self.orden.pk}/entrega"

    def pagar(self, monto):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )

    def lista_y_pagada(self, monto="16000"):
        self.pagar(monto)
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

    def entregar(self, *verificaciones):
        if not verificaciones:
            verificaciones = (
                {"prenda": self.camisa_1.pk, "coincide": True},
                {"prenda": self.camisa_2.pk, "coincide": True},
            )
        return self.client.post(self.url, {"prendas": list(verificaciones)}, format="json")

    def test_verificadas_las_prendas_y_pagada_la_orden_queda_entregada(self):
        self.lista_y_pagada()

        response = self.entregar()

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.ENTREGADA)
        self.assertIsNotNone(self.orden.fecha_entrega)
        evento = self.orden.historial.last()
        self.assertEqual(evento.tipo_evento, Evento.ENTREGA)
        self.assertEqual(evento.usuario, self.recepcionista)
        self.assertIn("2 prendas verificadas, todas coinciden", evento.detalle)

    def test_una_prenda_que_no_coincide_exige_observacion_y_foto_y_deja_la_orden_con_novedad(self):
        self.lista_y_pagada()
        for incompleta in (
            {"observacion": "  ", "foto": data_url(JPEG)},
            {"observacion": "Mancha en el cuello"},
        ):
            with self.subTest(incompleta=incompleta):
                response = self.entregar(
                    {"prenda": self.camisa_1.pk, "coincide": True},
                    {"prenda": self.camisa_2.pk, "coincide": False, **incompleta},
                )

                self.assertEqual(response.status_code, 400)
        self.assertFalse(Novedad.objects.exists())

        response = self.entregar(
            {"prenda": self.camisa_1.pk, "coincide": True},
            {
                "prenda": self.camisa_2.pk,
                "coincide": False,
                "observacion": "Mancha en el cuello",
                "foto": data_url(JPEG),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        evento = self.orden.historial.last()
        self.assertEqual(evento.tipo_evento, Evento.NOVEDAD)
        self.assertIn("Mancha en el cuello (con foto)", evento.detalle)

    def test_con_pago_incompleto_no_se_entrega_e_indica_el_saldo(self):
        self.lista_y_pagada(monto="10000")

        response = self.entregar()

        self.assertEqual(response.status_code, 400)
        self.assertIn("saldo pendiente $6000", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)
        self.assertNotEqual(self.orden.historial.last().tipo_evento, Evento.ENTREGA)

    def test_solo_se_entrega_desde_lista_para_entrega(self):
        self.pagar("16000")

        response = self.entregar()

        self.assertEqual(response.status_code, 400)
        self.assertIn("Lista para entrega", str(response.json()))

    def test_hay_que_verificar_cada_prenda_una_sola_vez(self):
        self.lista_y_pagada()
        uno = {"prenda": self.camisa_1.pk, "coincide": True}

        for verificaciones in ((uno,), (uno, uno), (uno, {"prenda": 999, "coincide": True})):
            self.assertEqual(self.entregar(*verificaciones).status_code, 400)
        self.assertEqual(self.client.post(self.url, {"prendas": []}, format="json").status_code, 400)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)

    def test_el_operario_no_registra_entregas(self):
        self.lista_y_pagada()
        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_authenticate(operario)

        self.assertEqual(self.entregar().status_code, 403)



class CambiarEstadoApiTests(CatalogoDePruebaMixin, APITestCase):
    SECUENCIA = ("Clasificada", "En proceso", "Control de calidad", "Lista para entrega")

    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        self.registrar(self.prenda(self.planchado), self.prenda(self.lavado, color="rojo"))
        self.orden = Orden.objects.get()
        self.operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        abrir_turno(self.operario)
        self.otro_operario = User.objects.create_user(
            username="otro", password="x", rol=User.Rol.OPERARIO
        )
        self.administrador = User.objects.create_user(
            username="admin", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.url = f"/api/ordenes/{self.orden.pk}/estado"

    def con_abono(self, operario=None):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": "4800", "metodo": "efectivo"},
            format="json",
        )
        if operario is not None:
            Orden.objects.filter(pk=self.orden.pk).update(operario=operario)

    def poner_estado(self, estado):
        Orden.objects.filter(pk=self.orden.pk).update(estado=estado)

    def cambiar(self, usuario, estado):
        self.client.force_authenticate(usuario)
        return self.client.post(self.url, {"estado": estado}, format="json")

    def test_la_recepcionista_clasifica_y_el_operario_asignado_recorre_el_resto(self):
        self.con_abono(self.operario)
        self.assertEqual(self.cambiar(self.recepcionista, "Clasificada").status_code, 200)
        previo = self.orden.historial.count()

        anterior = "Clasificada"
        for estado in self.SECUENCIA[1:]:
            response = self.cambiar(self.operario, estado)
            self.assertEqual(response.status_code, 200, response.json())
            evento = self.orden.historial.last()
            self.assertEqual(evento.tipo_evento, Evento.CAMBIO_ESTADO)
            self.assertEqual(evento.usuario, self.operario)
            self.assertEqual(evento.detalle, f"{anterior} → {estado}")
            anterior = estado

        self.assertEqual(self.orden.historial.count(), previo + len(self.SECUENCIA) - 1)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)

    def test_el_operario_asignado_no_clasifica_la_orden(self):
        self.con_abono(self.operario)
        previo = self.orden.historial.count()

        self.assertEqual(self.cambiar(self.operario, "Clasificada").status_code, 403)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.RECIBIDA)
        self.assertEqual(self.orden.historial.count(), previo)

    def test_el_operario_no_cambia_ordenes_de_otro_ni_sin_asignar(self):
        self.con_abono(self.otro_operario)
        self.poner_estado(Orden.Estado.CLASIFICADA)
        previo = self.orden.historial.count()
        self.assertEqual(self.cambiar(self.operario, "En proceso").status_code, 403)

        Orden.objects.filter(pk=self.orden.pk).update(operario=None)
        self.assertEqual(self.cambiar(self.operario, "En proceso").status_code, 403)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CLASIFICADA)
        self.assertEqual(self.orden.historial.count(), previo)

    def test_el_administrador_cambia_cualquier_orden(self):
        self.con_abono(self.otro_operario)

        response = self.cambiar(self.administrador, "Clasificada")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.orden.historial.last().usuario, self.administrador)

    def test_la_recepcionista_no_cambia_estados_posteriores_a_clasificada(self):
        self.con_abono(self.operario)
        self.poner_estado(Orden.Estado.CLASIFICADA)

        self.assertEqual(self.cambiar(self.recepcionista, "En proceso").status_code, 403)

    def test_una_orden_sin_operario_no_pasa_a_en_proceso(self):
        self.con_abono()
        self.poner_estado(Orden.Estado.CLASIFICADA)

        response = self.cambiar(self.administrador, "En proceso")

        self.assertEqual(response.status_code, 400)
        self.assertIn("operario asignado", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CLASIFICADA)

    def test_una_orden_en_espera_no_se_mueve(self):
        response = self.cambiar(self.administrador, "Clasificada")

        self.assertEqual(response.status_code, 400)
        self.assertIn("abono minimo", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)

    def test_no_se_saltan_pasos_ni_se_retrocede(self):
        self.con_abono(self.operario)

        salto = self.cambiar(self.administrador, "Lista para entrega")
        self.assertEqual(salto.status_code, 400)
        self.assertIn('No se puede pasar de "Recibida" a "Lista para entrega"', str(salto.json()))

        self.poner_estado(Orden.Estado.EN_PROCESO)
        self.assertEqual(self.cambiar(self.operario, "Clasificada").status_code, 400)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.EN_PROCESO)

    def test_la_entrega_no_se_hace_por_este_endpoint(self):
        self.con_abono(self.operario)
        self.poner_estado(Orden.Estado.LISTA)

        self.assertEqual(self.cambiar(self.administrador, "Entregada").status_code, 400)

    def test_un_estado_desconocido_se_rechaza(self):
        self.con_abono(self.operario)

        self.assertEqual(self.cambiar(self.operario, "Volando").status_code, 400)

    def test_el_reproceso_vuelve_a_en_proceso_las_veces_que_haga_falta(self):
        self.con_abono(self.operario)
        self.poner_estado(Orden.Estado.CONTROL_CALIDAD)

        for _ in range(2):
            self.assertEqual(self.cambiar(self.operario, "En proceso").status_code, 200)
            self.assertEqual(self.cambiar(self.operario, "Control de calidad").status_code, 200)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.numero_reprocesos, 2)
        self.assertEqual(self.orden.valor_total, Decimal("16000"))

    def test_si_falla_la_base_no_se_aplica_ningun_cambio(self):
        self.con_abono(self.operario)

        previo = self.orden.historial.count()

        with (
            mock.patch.object(Orden, "save", side_effect=OperationalError("sin conexion")),
            self.assertLogs("ordenes.historial", level="ERROR"),
        ):
            response = self.cambiar(self.recepcionista, "Clasificada")

        self.assertEqual(response.status_code, 503)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.RECIBIDA)
        self.assertEqual(self.orden.historial.count(), previo)


class AsignarOperarioApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # 16000 de valor total; abono minimo 4800.
        self.registrar(self.prenda(self.lavado, self.planchado))
        self.orden = Orden.objects.get()
        self.operario = User.objects.create_user(
            username="op1", password="x", rol=User.Rol.OPERARIO, first_name="Luis"
        )
        self.otro_operario = User.objects.create_user(
            username="op2", password="x", rol=User.Rol.OPERARIO, first_name="Marta"
        )
        abrir_turno(self.operario, self.otro_operario)
        self.admin = User.objects.create_user(
            username="jefe", password="x", rol=User.Rol.ADMINISTRADOR
        )

    def pagar(self, monto):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )

    def asignar(self, operario):
        pk = operario.pk if isinstance(operario, User) else operario
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/asignacion", {"operario": pk}, format="json"
        )

    def eventos(self, tipo):
        return HistorialOrden.objects.filter(orden=self.orden, tipo_evento=tipo)

    def fijar_estado(self, estado):
        Orden.objects.filter(pk=self.orden.pk).update(estado=estado)

    def desactivar(self, usuario):
        usuario.is_active = False
        usuario.save()

    def test_con_abono_la_recepcionista_asigna_y_queda_en_el_historial(self):
        self.pagar("4800")

        response = self.asignar(self.operario)

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["operario"], self.operario.pk)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.operario)
        self.assertEqual(self.orden.actualizado_por, self.recepcionista)
        evento = self.eventos(Evento.ASIGNACION).get()
        self.assertEqual(evento.usuario, self.recepcionista)
        self.assertEqual(evento.detalle, "Asignada a Luis")
        self.assertIsNotNone(evento.fecha)

    def test_el_administrador_tambien_asigna(self):
        self.pagar("4800")
        self.client.force_authenticate(self.admin)

        self.assertEqual(self.asignar(self.operario).status_code, 200)
        self.assertEqual(self.eventos(Evento.ASIGNACION).get().usuario, self.admin)

    def test_sin_abono_rechaza_e_indica_que_se_requiere(self):
        self.pagar("1000")

        response = self.asignar(self.operario)

        self.assertEqual(response.status_code, 400)
        self.assertIn("abono minimo de $4800", str(response.json()))
        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)
        self.assertFalse(self.eventos(Evento.ASIGNACION).exists())

    def test_no_asigna_una_orden_en_espera(self):
        self.pagar("4800")
        self.fijar_estado(Orden.Estado.EN_ESPERA)

        response = self.asignar(self.operario)

        self.assertEqual(response.status_code, 400)
        self.assertIn("En espera", str(response.json()))

    def test_no_asigna_a_un_operario_inactivo(self):
        self.pagar("4800")
        self.desactivar(self.operario)

        response = self.asignar(self.operario)

        self.assertEqual(response.status_code, 400)
        self.assertIn("operario activo", str(response.json()))

    def test_no_asigna_a_quien_no_es_operario_ni_a_ids_invalidos(self):
        self.pagar("4800")

        for invalido in (self.recepcionista, self.admin, 999999, "abc", None):
            with self.subTest(invalido=invalido):
                self.assertEqual(self.asignar(invalido).status_code, 400)
        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)

    def test_reasigna_en_recibida_y_en_clasificada(self):
        self.pagar("4800")
        self.asignar(self.operario)

        self.assertEqual(self.asignar(self.otro_operario).status_code, 200)
        self.fijar_estado(Orden.Estado.CLASIFICADA)
        self.assertEqual(self.asignar(self.operario).status_code, 200)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.operario)
        detalles = list(self.eventos(Evento.REASIGNACION).values_list("detalle", flat=True))
        self.assertEqual(detalles, ["Luis → Marta", "Marta → Luis"])

    def test_reasignar_al_mismo_operario_se_rechaza_sin_ensuciar_el_historial(self):
        self.pagar("4800")
        self.asignar(self.operario)

        self.assertEqual(self.asignar(self.operario).status_code, 400)
        self.assertFalse(self.eventos(Evento.REASIGNACION).exists())

    def test_en_proceso_la_orden_queda_fija(self):
        self.pagar("4800")
        self.asignar(self.operario)
        self.fijar_estado(Orden.Estado.EN_PROCESO)

        self.assertEqual(self.asignar(self.otro_operario).status_code, 400)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.asignar(self.otro_operario).status_code, 400)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.operario)

    def test_el_admin_reasigna_en_proceso_si_el_operario_fue_desactivado(self):
        self.pagar("4800")
        self.asignar(self.operario)
        self.fijar_estado(Orden.Estado.EN_PROCESO)
        self.desactivar(self.operario)

        self.assertEqual(self.asignar(self.otro_operario).status_code, 400)
        self.client.force_authenticate(self.admin)
        response = self.asignar(self.otro_operario)

        self.assertEqual(response.status_code, 200, response.json())
        evento = self.eventos(Evento.REASIGNACION).get()
        self.assertEqual(evento.usuario, self.admin)
        self.assertIn("desactivado", evento.detalle)

    def test_no_reasigna_una_orden_lista_entregada_o_cancelada(self):
        self.pagar("4800")
        self.asignar(self.operario)
        self.desactivar(self.operario)
        self.client.force_authenticate(self.admin)

        for estado in (Orden.Estado.LISTA, Orden.Estado.ENTREGADA, Orden.Estado.CANCELADA):
            with self.subTest(estado=estado):
                self.fijar_estado(estado)
                self.assertEqual(self.asignar(self.otro_operario).status_code, 400)

    def test_el_operario_recibe_403_al_asignar_o_reasignar(self):
        self.pagar("4800")
        self.client.force_authenticate(self.operario)
        self.assertEqual(self.asignar(self.operario).status_code, 403)

        self.client.force_authenticate(self.recepcionista)
        self.asignar(self.operario)
        self.client.force_authenticate(self.operario)
        self.assertEqual(self.asignar(self.otro_operario).status_code, 403)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.operario)

    def test_sin_sesion_no_asigna(self):
        self.client.force_authenticate(None)

        self.assertIn(self.asignar(self.operario).status_code, (401, 403))

    def test_una_peticion_rechazada_no_deja_cambios_ni_eventos(self):
        self.pagar("4800")
        antes = HistorialOrden.objects.count()

        self.assertEqual(self.asignar(None).status_code, 400)

        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)
        self.assertEqual(HistorialOrden.objects.count(), antes)

    def test_si_falla_el_historial_no_queda_la_asignacion(self):
        self.pagar("4800")

        with mock.patch("ordenes.views.registrar_evento", side_effect=OperationalError("caida")):
            response = self.asignar(self.operario)

        self.assertEqual(response.status_code, 503)
        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)

    def test_lista_solo_operarios_activos_para_recepcion_y_admin(self):
        User.objects.create_user(
            username="op3", password="x", rol=User.Rol.OPERARIO, is_active=False
        )

        response = self.client.get("/api/operarios")

        self.assertEqual(response.status_code, 200)
        ids = {o["id"] for o in response.json()}
        self.assertEqual(ids, {self.operario.pk, self.otro_operario.pk})
        self.client.force_authenticate(self.operario)
        self.assertEqual(self.client.get("/api/operarios").status_code, 403)



class BandejaOperarioApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.operario = User.objects.create_user(
            username="op1", password="x", rol=User.Rol.OPERARIO
        )
        self.otro_operario = User.objects.create_user(
            username="op2", password="x", rol=User.Rol.OPERARIO
        )
        abrir_turno(self.operario, self.otro_operario)

    def orden_asignada(self, operario):
        self.client.force_authenticate(self.recepcionista)
        pk = self.registrar(self.prenda(self.lavado, self.planchado, color="azul")).json()["id"]
        self.client.post(
            f"/api/ordenes/{pk}/pagos", {"monto": "4800", "metodo": "efectivo"}, format="json"
        )
        self.client.post(f"/api/ordenes/{pk}/asignacion", {"operario": operario.pk}, format="json")
        return Orden.objects.get(pk=pk)

    def bandeja(self, usuario=None):
        self.client.force_authenticate(usuario or self.operario)
        return self.client.get("/api/ordenes/bandeja")

    def test_el_operario_ve_solo_sus_ordenes_pendientes_con_codigo_estado_prendas_y_fecha(self):
        mia = self.orden_asignada(self.operario)
        self.orden_asignada(self.otro_operario)

        response = self.bandeja()

        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertEqual([o["id"] for o in datos], [mia.pk])
        orden = datos[0]
        self.assertEqual(orden["codigo"], mia.codigo)
        self.assertEqual(orden["estado"], Orden.Estado.RECIBIDA)
        self.assertEqual(orden["fecha_estimada_entrega"], mia.fecha_estimada_entrega.isoformat())
        prenda = orden["prendas"][0]
        self.assertEqual(prenda["tipo_prenda_nombre"], "Camisa")
        self.assertEqual(prenda["cantidad"], 1)
        self.assertEqual(prenda["color"], "azul")
        self.assertEqual(prenda["servicios"], ["Lavado", "Planchado"])

    def test_la_bandeja_no_expone_cliente_ni_valores(self):
        self.orden_asignada(self.operario)

        orden = self.bandeja().json()[0]

        for campo in ("cliente", "cliente_nombre", "valor_total", "total_pagado", "saldo_pendiente"):
            self.assertNotIn(campo, orden)
        self.assertNotIn("valor_aplicado", str(orden))

    def test_sin_ordenes_asignadas_la_bandeja_esta_vacia(self):
        self.orden_asignada(self.otro_operario)

        response = self.bandeja()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_no_muestra_entregadas_ni_canceladas(self):
        pendiente = self.orden_asignada(self.operario)
        for estado in (Orden.Estado.ENTREGADA, Orden.Estado.CANCELADA):
            orden = self.orden_asignada(self.operario)
            Orden.objects.filter(pk=orden.pk).update(estado=estado)

        self.assertEqual([o["id"] for o in self.bandeja().json()], [pendiente.pk])

    def test_muestra_las_ordenes_en_cualquier_estado_pendiente(self):
        estados = (
            Orden.Estado.RECIBIDA,
            Orden.Estado.CLASIFICADA,
            Orden.Estado.EN_PROCESO,
            Orden.Estado.CONTROL_CALIDAD,
            Orden.Estado.LISTA,
        )
        for estado in estados:
            orden = self.orden_asignada(self.operario)
            Orden.objects.filter(pk=orden.pk).update(estado=estado)

        self.assertCountEqual([o["estado"] for o in self.bandeja().json()], estados)

    def test_las_ordenes_en_espera_no_aparecen(self):
        self.client.force_authenticate(self.recepcionista)
        self.registrar(self.prenda(self.lavado))

        self.assertEqual(self.bandeja().json(), [])

    def test_toda_orden_de_la_bandeja_tiene_fecha_estimada(self):
        self.orden_asignada(self.operario)
        self.orden_asignada(self.operario)

        self.assertTrue(all(o["fecha_estimada_entrega"] for o in self.bandeja().json()))

    def test_una_orden_reasignada_pasa_a_la_bandeja_del_nuevo_operario(self):
        orden = self.orden_asignada(self.operario)
        self.client.post(
            f"/api/ordenes/{orden.pk}/asignacion", {"operario": self.otro_operario.pk}, format="json"
        )

        self.assertEqual(self.bandeja().json(), [])
        self.assertEqual([o["id"] for o in self.bandeja(self.otro_operario).json()], [orden.pk])

    def test_el_operario_no_abre_por_la_api_una_orden_ajena(self):
        ajena = self.orden_asignada(self.otro_operario)
        sin_asignar = self.registrar(self.prenda(self.lavado)).json()["id"]
        self.client.force_authenticate(self.operario)

        self.assertEqual(self.client.get(f"/api/ordenes/{ajena.pk}").status_code, 403)
        self.assertEqual(self.client.get(f"/api/ordenes/{sin_asignar}").status_code, 403)

    def test_el_operario_si_abre_su_propia_orden(self):
        mia = self.orden_asignada(self.operario)
        self.client.force_authenticate(self.operario)

        self.assertEqual(self.client.get(f"/api/ordenes/{mia.pk}").status_code, 200)

    def test_el_listado_general_solo_le_muestra_al_operario_sus_ordenes(self):
        mia = self.orden_asignada(self.operario)
        self.orden_asignada(self.otro_operario)
        self.client.force_authenticate(self.operario)

        response = self.client.get("/api/ordenes")

        self.assertEqual([o["id"] for o in response.json()], [mia.pk])

    def test_recepcion_y_admin_siguen_viendo_todas_las_ordenes(self):
        self.orden_asignada(self.operario)
        self.orden_asignada(self.otro_operario)
        admin = User.objects.create_user(username="jefe", password="x", rol=User.Rol.ADMINISTRADOR)

        for usuario in (self.recepcionista, admin):
            with self.subTest(usuario=usuario.username):
                self.client.force_authenticate(usuario)
                ordenes = self.client.get("/api/ordenes").json()
                self.assertEqual(len(ordenes), 2)
                self.assertEqual(
                    self.client.get(f"/api/ordenes/{ordenes[0]['id']}").status_code, 200
                )

    def test_la_bandeja_es_solo_para_operarios(self):
        admin = User.objects.create_user(username="jefe", password="x", rol=User.Rol.ADMINISTRADOR)

        self.assertEqual(self.bandeja(self.recepcionista).status_code, 403)
        self.assertEqual(self.bandeja(admin).status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get("/api/ordenes/bandeja").status_code, (401, 403))

    def test_la_bandeja_no_admite_escritura(self):
        self.client.force_authenticate(self.operario)

        self.assertEqual(self.client.post("/api/ordenes/bandeja", {}).status_code, 405)

    def test_las_consultas_no_crecen_con_el_numero_de_ordenes(self):
        self.orden_asignada(self.operario)
        with self.assertNumQueries(6):
            self.bandeja()

        for _ in range(3):
            self.orden_asignada(self.operario)
        with self.assertNumQueries(6):
            self.assertEqual(len(self.bandeja().json()), 4)


class MaterialYServiciosPorPrendaTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.tinte = Servicio.objects.create(nombre="Tintura")
        self.tarifa(self.camisa, self.tinte, "1500")
        self.client.force_authenticate(self.recepcionista)

    def test_la_orden_exige_material_en_cada_prenda(self):
        sin_material = self.prenda(self.planchado)
        del sin_material["material"]

        response = self.registrar(sin_material)

        self.assertEqual(response.status_code, 400)
        self.assertIn("material", str(response.json()))
        self.assertFalse(Orden.objects.exists())

    def test_agregar_prenda_tambien_exige_material(self):
        orden = self.registrar(self.prenda(self.planchado)).json()
        sin_material = self.prenda(self.planchado)
        del sin_material["material"]

        response = self.client.post(f"/api/ordenes/{orden['id']}/prendas", sin_material, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("material", response.json())

    def test_rechaza_un_material_inexistente(self):
        response = self.registrar(self.prenda(self.planchado, material=9999))

        self.assertEqual(response.status_code, 400)

    def test_el_material_se_guarda_y_se_muestra_en_orden_bandeja_y_entrega(self):
        datos = self.registrar(self.prenda(self.planchado, material=self.jean.pk)).json()

        prenda = datos["detalle_prendas"][0]
        self.assertEqual((prenda["material"], prenda["material_nombre"]), (self.jean.pk, "Jean"))
        self.assertEqual(Prenda.objects.get().material, self.jean)

        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        Orden.objects.filter(pk=datos["id"]).update(operario=operario, estado=Orden.Estado.RECIBIDA)
        self.client.force_authenticate(operario)
        bandeja = self.client.get("/api/ordenes/bandeja").json()
        self.assertEqual(bandeja[0]["prendas"][0]["material_nombre"], "Jean")

    def test_una_prenda_anterior_sin_material_se_serializa_sin_material(self):
        datos = self.registrar(self.prenda(self.planchado)).json()
        Prenda.objects.update(material=None)

        prenda = self.client.get(f"/api/ordenes/{datos['id']}").json()["detalle_prendas"][0]

        self.assertIsNone(prenda["material"])
        self.assertIsNone(prenda["material_nombre"])

    def ejemplo_de_tres_camisas_y_dos_pantalones(self):
        self.tarifa(self.pantalon, self.planchado, "2500")
        self.tarifa(self.pantalon, self.lavado, "0", "3000")
        self.tarifa(self.pantalon, self.tinte, "1000")
        return self.registrar(
            self.prenda(self.lavado, peso="2"),
            self.prenda(self.lavado, self.planchado, peso="1", material=self.jean.pk),
            self.prenda(self.tinte, peso="1"),
            self.prenda(self.planchado, tipo=self.pantalon, peso="1"),
            self.prenda(self.planchado, self.lavado, self.tinte, tipo=self.pantalon, peso="1.5"),
        )

    def test_servicios_distintos_por_prenda_suman_el_subtotal_y_congelan_cada_valor(self):
        response = self.ejemplo_de_tres_camisas_y_dos_pantalones()

        self.assertEqual(response.status_code, 201, response.json())
        # 8000 + (4000 + 6000) + 1500 + 2500 + (2500 + 4500 + 1000)
        self.assertEqual(Decimal(response.json()["subtotal"]), Decimal("30000"))
        lineas = [
            [(s["servicio_nombre"], Decimal(s["valor_aplicado"])) for s in p["servicios"]]
            for p in response.json()["detalle_prendas"]
        ]
        self.assertEqual(
            lineas,
            [
                [("Lavado", Decimal("8000"))],
                [("Lavado", Decimal("4000")), ("Planchado", Decimal("6000"))],
                [("Tintura", Decimal("1500"))],
                [("Planchado", Decimal("2500"))],
                [
                    ("Planchado", Decimal("2500")),
                    ("Lavado", Decimal("4500")),
                    ("Tintura", Decimal("1000")),
                ],
            ],
        )
        self.assertEqual(OrdenServicio.objects.count(), 8)

    def test_el_valor_cobrado_no_cambia_si_la_tarifa_sube_despues(self):
        datos = self.ejemplo_de_tres_camisas_y_dos_pantalones().json()
        Tarifa.objects.update(valor_base=Decimal("99999"), precio_por_kilo=Decimal("99999"))
        self.facil.factor = Decimal("5")
        self.facil.save()

        orden = self.client.get(f"/api/ordenes/{datos['id']}").json()

        self.assertEqual(Decimal(orden["detalle_prendas"][0]["servicios"][0]["valor_aplicado"]), Decimal("8000"))
        self.assertEqual(Decimal(orden["subtotal"]), Decimal("30000"))

    def test_el_descuento_se_aplica_sobre_el_total_de_las_prendas(self):
        ReglaDescuento.objects.create(
            nombre="Diez",
            tipo=ReglaDescuento.Tipo.PORCENTAJE,
            valor=Decimal("10"),
            vigente_desde=date(2020, 1, 1),
        )

        datos = self.ejemplo_de_tres_camisas_y_dos_pantalones().json()

        self.assertEqual(Decimal(datos["subtotal"]), Decimal("30000"))
        self.assertEqual(Decimal(datos["descuento"]), Decimal("3000"))
        self.assertEqual(Decimal(datos["valor_total"]), Decimal("27000"))


class PrecioPorServicioTests(CatalogoDePruebaMixin, APITestCase):
    """Valor base + peso x precio por kilo, por el factor del nivel del material."""

    def setUp(self):
        self.crear_catalogo()
        Tarifa.objects.all().delete()
        self.tarifa(None, self.planchado, "5000", "8000")
        self.lino = Material.objects.create(nombre="Lino", nivel_dificultad=self.dificil)
        self.client.force_authenticate(self.recepcionista)

    def cobrar(self, peso, material=None, tipo=None, servicio=None):
        response = self.registrar(
            self.prenda(servicio or self.planchado, peso=peso, material=(material or self.jean).pk, tipo=tipo)
        )
        self.assertEqual(response.status_code, 201, response.json())
        return Decimal(response.json()["valor_total"])

    def test_jean_de_07_kg_nivel_facil_cuesta_10600(self):
        self.assertEqual(self.cobrar("0.7"), Decimal("10600"))

    def test_lino_de_02_kg_nivel_dificil_se_redondea_de_10560_a_10600(self):
        self.assertEqual(self.cobrar("0.2", material=self.lino), Decimal("10600"))

    def test_redondea_a_la_centena_mas_cercana(self):
        self.assertEqual(redondear_a_100(Decimal("10540")), Decimal("10500"))
        self.assertEqual(redondear_a_100(Decimal("10560")), Decimal("10600"))
        self.assertEqual(redondear_a_100(Decimal("10550")), Decimal("10600"))
        self.assertEqual(redondear_a_100(Decimal("49")), Decimal("0"))

    def test_el_cobro_de_la_linea_es_el_precio_de_una_prenda_por_la_cantidad(self):
        response = self.registrar(self.prenda(self.planchado, peso="0.7", cantidad=3))

        self.assertEqual(Decimal(response.json()["valor_total"]), Decimal("31800"))

    def test_congela_el_desglose_para_auditar_el_calculo(self):
        datos = self.registrar(self.prenda(self.planchado, peso="0.2", material=self.lino.pk)).json()

        linea = OrdenServicio.objects.get()
        self.assertEqual(
            (linea.valor_base, linea.precio_por_kilo, linea.peso, linea.nivel_dificultad, linea.factor, linea.es_excepcion),
            (Decimal("5000"), Decimal("8000"), Decimal("0.20"), "Dificil", Decimal("1.60"), False),
        )
        self.assertEqual(linea.valor_aplicado, Decimal("10600"))
        servicio = datos["detalle_prendas"][0]["servicios"][0]
        self.assertEqual(servicio["nivel_dificultad"], "Dificil")
        self.assertEqual(servicio["es_excepcion"], False)

    def test_cambiar_el_factor_y_el_precio_por_kilo_solo_afecta_a_las_ordenes_nuevas(self):
        antes = self.registrar(self.prenda(self.planchado, peso="0.7")).json()["id"]
        admin = User.objects.create_user(username="admin", password="x", rol=User.Rol.ADMINISTRADOR)
        self.client.force_authenticate(admin)
        self.client.patch(f"/api/catalogo/niveles-dificultad/{self.facil.pk}", {"factor": "1.10"}, format="json")
        general = Tarifa.objects.get(tipo_prenda__isnull=True)
        self.client.patch(f"/api/catalogo/tarifas/{general.pk}", {"precio_por_kilo": "9000"}, format="json")
        self.client.force_authenticate(self.recepcionista)

        despues = self.registrar(self.prenda(self.planchado, peso="0.7")).json()

        # (5000 + 0,7 x 9000) x 1,1 = 12430 -> 12400; la anterior conserva 10600.
        self.assertEqual(Decimal(despues["valor_total"]), Decimal("12400"))
        self.assertEqual(Orden.objects.get(pk=antes).valor_total, Decimal("10600"))

    def test_la_excepcion_por_tipo_tiene_prioridad_sobre_la_general(self):
        self.tarifa(self.pantalon, self.planchado, "1000", "0")

        self.assertEqual(self.cobrar("5", tipo=self.pantalon), Decimal("1000"))
        self.assertEqual(self.cobrar("5", tipo=self.camisa), Decimal("45000"))
        linea = OrdenServicio.objects.filter(prenda__tipo_prenda=self.pantalon).get()
        self.assertTrue(linea.es_excepcion)

    def test_un_tipo_sin_excepcion_usa_la_general_aunque_sea_nuevo(self):
        cobija = TipoPrenda.objects.create(nombre="Cobija")

        self.assertEqual(self.cobrar("1", tipo=cobija), Decimal("13000"))

    def test_una_tarifa_vencida_no_se_usa(self):
        Tarifa.objects.all().delete()
        self.tarifa(None, self.planchado, "5000", "8000", vigente_hasta=date(2021, 1, 1))

        response = self.registrar(self.prenda(self.planchado, peso="1"))

        self.assertEqual(response.status_code, 400)
        self.assertIn("No hay tarifa vigente", str(response.json()))
        self.assertFalse(Orden.objects.exists())

    def test_una_tarifa_que_empieza_manana_no_se_usa_hoy(self):
        Tarifa.objects.all().delete()
        self.tarifa(None, self.planchado, "5000", "8000", vigente_desde=date(2999, 1, 1))

        self.assertEqual(self.registrar(self.prenda(self.planchado, peso="1")).status_code, 400)

    def test_el_descuento_y_el_abono_se_calculan_sobre_el_total_redondeado(self):
        ReglaDescuento.objects.create(
            nombre="Diez", tipo=ReglaDescuento.Tipo.PORCENTAJE, valor=Decimal("10"), vigente_desde=date(2020, 1, 1)
        )

        datos = self.registrar(self.prenda(self.planchado, peso="0.7", material=self.lino.pk)).json()

        # (5000 + 5600) x 1,6 = 16960 -> 17000; 10 % = 1700; total 15300; abono 4590.
        self.assertEqual(Decimal(datos["subtotal"]), Decimal("17000"))
        self.assertEqual(Decimal(datos["descuento"]), Decimal("1700"))
        self.assertEqual(Decimal(datos["valor_total"]), Decimal("15300"))
        self.assertEqual(Decimal(datos["abono_requerido"]), Decimal("4590"))

    def test_una_prenda_anterior_sin_material_usa_factor_uno(self):
        orden = self.registrar(self.prenda(self.planchado, peso="1")).json()
        Prenda.objects.update(material=None)

        response = self.client.post(
            f"/api/ordenes/{orden['id']}/prendas/{Prenda.objects.get().pk}/servicios",
            {"servicio": self.lavado.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 400)  # lavado no tiene tarifa
        self.tarifa(None, self.lavado, "0", "1000")
        response = self.client.post(
            f"/api/ordenes/{orden['id']}/prendas/{Prenda.objects.get().pk}/servicios",
            {"servicio": self.lavado.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.json())
        linea = OrdenServicio.objects.get(tarifa__servicio=self.lavado)
        self.assertEqual((linea.factor, linea.nivel_dificultad, linea.valor_aplicado), (Decimal("1"), "", Decimal("1000")))

    def test_agregar_un_servicio_a_una_prenda_sin_peso_se_rechaza(self):
        orden = self.registrar(self.prenda(self.planchado, peso="1")).json()
        Prenda.objects.update(peso=None)
        self.tarifa(None, self.lavado, "0", "1000")

        response = self.client.post(
            f"/api/ordenes/{orden['id']}/prendas/{Prenda.objects.get().pk}/servicios",
            {"servicio": self.lavado.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("peso", str(response.json()))

    def test_agregar_prenda_exige_peso_y_cotiza_con_el_material(self):
        orden = self.registrar(self.prenda(self.planchado, peso="1")).json()
        sin_peso = self.prenda(self.planchado)
        del sin_peso["peso"]

        rechazada = self.client.post(f"/api/ordenes/{orden['id']}/prendas", sin_peso, format="json")
        aceptada = self.client.post(
            f"/api/ordenes/{orden['id']}/prendas",
            self.prenda(self.planchado, peso="0.2", material=self.lino.pk),
            format="json",
        )

        self.assertEqual(rechazada.status_code, 400)
        self.assertEqual(aceptada.status_code, 201)
        # 13000 de la primera + 10600 de la segunda.
        self.assertEqual(Decimal(aceptada.json()["valor_total"]), Decimal("23600"))

    def test_operario_y_recepcion_no_editan_tarifas_ni_niveles(self):
        general = Tarifa.objects.get()
        for rol in (User.Rol.RECEPCIONISTA, User.Rol.OPERARIO):
            self.client.force_authenticate(User.objects.create_user(username=f"u-{rol}", password="x", rol=rol))
            for ruta, datos in (
                (f"tarifas/{general.pk}", {"precio_por_kilo": "1"}),
                (f"niveles-dificultad/{self.facil.pk}", {"factor": "9"}),
            ):
                with self.subTest(rol=rol, ruta=ruta):
                    self.assertEqual(self.client.patch(f"/api/catalogo/{ruta}", datos, format="json").status_code, 403)
        general.refresh_from_db()
        self.assertEqual(general.precio_por_kilo, Decimal("8000"))


class HistorialClienteApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.antigua = crear_orden(codigo="SW-ANTIGUA")
        self.cancelada = crear_orden(codigo="SW-CANCELA")
        self.reciente = crear_orden(codigo="SW-RECIENT")
        self.cliente = self.antigua.cliente
        for dia, orden, estado, total in (
            (1, self.antigua, Orden.Estado.EN_ESPERA, "20000"),
            (2, self.cancelada, Orden.Estado.CANCELADA, "50000"),
            (3, self.reciente, Orden.Estado.RECIBIDA, "35000"),
        ):
            Orden.objects.filter(pk=orden.pk).update(
                creado_en=datetime(2026, 5, dia, tzinfo=dt_timezone.utc), estado=estado, valor_total=Decimal(total)
            )
        otro = Cliente.objects.create(documento="555", nombre_completo="Otro", telefono="300")
        Orden.objects.create(cliente=otro, recepcionista=self.antigua.recepcionista)
        self.url = f"/api/clientes/{self.cliente.pk}/ordenes"

    def test_lista_todas_las_ordenes_del_cliente_de_la_mas_reciente_a_la_mas_antigua(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertEqual(
            [(o["codigo"], o["estado"], o["valor_total"]) for o in datos["ordenes"]],
            [
                ("SW-RECIENT", "Recibida", "35000.00"),
                ("SW-CANCELA", "Cancelada", "50000.00"),
                ("SW-ANTIGUA", "En espera", "20000.00"),
            ],
        )
        self.assertTrue(all(o["creado_en"] and o["estado_pago"] for o in datos["ordenes"]))
        self.assertEqual(datos["cliente"], {"id": self.cliente.pk, "nombre_completo": "Ana Gomez"})

    def test_el_total_comprado_excluye_las_canceladas_y_el_conteo_las_incluye(self):
        self.client.force_login(self.admin)
        datos = self.client.get(self.url).json()

        self.assertEqual(datos["numero_ordenes"], 3)
        self.assertEqual(datos["total_comprado"], "55000.00")

    def test_un_cliente_sin_ordenes_recibe_lista_vacia_y_total_cero(self):
        nuevo = Cliente.objects.create(documento="777", nombre_completo="Nuevo", telefono="301")
        self.client.force_login(self.admin)
        datos = self.client.get(f"/api/clientes/{nuevo.pk}/ordenes").json()

        self.assertEqual(
            (datos["ordenes"], datos["numero_ordenes"], datos["total_comprado"]), ([], 0, "0.00")
        )

    def test_un_cliente_inexistente_responde_404(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/api/clientes/9999/ordenes").status_code, 404)

    def test_la_recepcionista_consulta_y_el_operario_recibe_403(self):
        self.client.force_login(self.antigua.recepcionista)
        self.assertEqual(self.client.get(self.url).status_code, 200)

        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_login(operario)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_la_consulta_no_permite_escribir(self):
        self.client.force_login(self.admin)
        for metodo in ("post", "put", "patch", "delete"):
            response = getattr(self.client, metodo)(self.url, {}, format="json")
            self.assertEqual(response.status_code, 405, metodo)


# 2026-05-10 03:00 UTC sigue siendo el 9 de mayo (22:00) en Bogota.
AHORA = datetime(2026, 5, 10, 3, 0, tzinfo=dt_timezone.utc)


@mock.patch("django.utils.timezone.now", return_value=AHORA)
class AlertasVencimientoApiTests(APITestCase):
    url = "/api/ordenes/alertas"

    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.operario = User.objects.create_user(
            username="op", password="x", rol=User.Rol.OPERARIO
        )
        abrir_turno(self.operario)

    def orden(self, codigo, estado, fecha, operario=None):
        orden = crear_orden(codigo=codigo)
        Orden.objects.filter(pk=orden.pk).update(
            estado=estado, fecha_estimada_entrega=fecha, operario=operario
        )
        return orden

    def alertas(self, usuario):
        self.client.force_login(usuario)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return [(a["codigo"], a["tipo"], a["dias"]) for a in response.json()]

    def test_prioriza_las_mas_retrasadas_y_luego_las_mas_proximas(self, _now):
        self.orden("SW-PROX2", Orden.Estado.CLASIFICADA, date(2026, 5, 11))
        self.orden("SW-RETR1", Orden.Estado.EN_PROCESO, date(2026, 5, 8))
        self.orden("SW-HOY", Orden.Estado.LISTA, date(2026, 5, 9))
        self.orden("SW-RETR3", Orden.Estado.RECIBIDA, date(2026, 5, 6))
        self.orden("SW-LEJOS", Orden.Estado.CONTROL_CALIDAD, date(2026, 5, 12))

        self.assertEqual(
            self.alertas(self.admin),
            [
                ("SW-RETR3", "retrasada", 3),
                ("SW-RETR1", "retrasada", 1),
                ("SW-HOY", "proxima", 0),
                ("SW-PROX2", "proxima", 2),
            ],
        )

    def test_hoy_es_la_fecha_de_bogota_y_no_la_de_utc(self, _now):
        self.orden("SW-HOY", Orden.Estado.EN_PROCESO, date(2026, 5, 9))

        self.assertEqual(self.alertas(self.admin), [("SW-HOY", "proxima", 0)])

    def test_excluye_en_espera_canceladas_y_entregadas(self, _now):
        vencida = date(2026, 5, 1)
        crear_orden(codigo="SW-ESPERA")
        self.orden("SW-CANCEL", Orden.Estado.CANCELADA, vencida)
        self.orden("SW-ENTREG", Orden.Estado.ENTREGADA, vencida)

        self.assertEqual(self.alertas(self.admin), [])

    def test_una_orden_con_novedad_sigue_alertando(self, _now):
        self.orden("SW-NOVEDAD", Orden.Estado.CON_NOVEDAD, date(2026, 5, 8))

        self.assertEqual(self.alertas(self.admin), [("SW-NOVEDAD", "retrasada", 1)])

    def test_la_recepcionista_ve_todas_y_el_operario_solo_las_suyas(self, _now):
        self.orden("SW-MIA", Orden.Estado.EN_PROCESO, date(2026, 5, 8), self.operario)
        self.orden("SW-OTRA", Orden.Estado.EN_PROCESO, date(2026, 5, 8))

        recepcionista = User.objects.get(username="recepcion")
        self.assertEqual(len(self.alertas(recepcionista)), 2)
        self.assertEqual(self.alertas(self.operario), [("SW-MIA", "retrasada", 1)])

    def test_si_la_base_falla_responde_500_registra_el_error_y_no_modifica_nada(self, _now):
        self.orden("SW-RETR", Orden.Estado.EN_PROCESO, date(2026, 5, 8))
        antes = list(Orden.objects.values_list("codigo", "estado", "fecha_estimada_entrega"))
        self.client.force_login(self.admin)
        self.client.raise_request_exception = False

        with mock.patch.object(
            Orden.objects, "filter", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("django.request", level="ERROR") as logs:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 500)
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.assertEqual(
            list(Orden.objects.values_list("codigo", "estado", "fecha_estimada_entrega")), antes
        )


def data_url(datos, tipo="image/jpeg"):
    return f"data:{tipo};base64,{base64.b64encode(datos).decode()}"


JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


class OrdenEnProcesoMixin(CatalogoDePruebaMixin):
    def setUp(self):
        self.crear_catalogo()
        self.admin = User.objects.create_user(
            username="admin", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.operario = User.objects.create_user(
            username="op", password="x", rol=User.Rol.OPERARIO
        )
        self.otro_operario = User.objects.create_user(
            username="op2", password="x", rol=User.Rol.OPERARIO
        )
        abrir_turno(self.operario, self.otro_operario)
        self.client.force_authenticate(self.recepcionista)
        self.registrar(self.prenda(self.planchado), self.prenda(self.planchado))
        self.orden = Orden.objects.get()
        self.camisa_1, self.camisa_2 = self.orden.prendas.all()
        Orden.objects.filter(pk=self.orden.pk).update(
            estado=Orden.Estado.EN_PROCESO, operario=self.operario, abono_alcanzado_en=date(2026, 5, 1)
        )
        self.url = f"/api/ordenes/{self.orden.pk}/novedades"

    def registrar_novedad(self, usuario=None, **datos):
        self.client.force_authenticate(usuario or self.operario)
        cuerpo = {"prenda": self.camisa_1.pk, "descripcion": "Mancha de tinta", "foto": data_url(JPEG)}
        cuerpo.update(datos)
        return self.client.post(self.url, {k: v for k, v in cuerpo.items() if v is not ...}, format="json")



class NovedadApiTests(OrdenEnProcesoMixin, APITestCase):
    def assertSinCambios(self, estado=Orden.Estado.EN_PROCESO):
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, estado)
        self.assertFalse(Novedad.objects.exists())
        self.assertFalse(FotoNovedad.objects.exists())
        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.NOVEDAD).exists())

    def test_el_operario_registra_la_novedad_con_foto_y_la_orden_queda_con_novedad(self):
        response = self.registrar_novedad()

        self.assertEqual(response.status_code, 201, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        novedad = Novedad.objects.get()
        self.assertEqual(
            (novedad.prenda, novedad.descripcion, novedad.origen, novedad.estado_anterior),
            (self.camisa_1, "Mancha de tinta", Novedad.Origen.PROCESO, Orden.Estado.EN_PROCESO),
        )
        self.assertEqual((novedad.foto.tipo, novedad.foto.tamano), ("image/jpeg", len(JPEG)))
        self.assertEqual(response.json()["foto_url"], f"/api/novedades/{novedad.pk}/foto")
        evento = self.orden.historial.last()
        self.assertEqual((evento.tipo_evento, evento.usuario), (Evento.NOVEDAD, self.operario))
        self.assertIn(str(self.camisa_1), evento.detalle)
        self.assertIn("Mancha de tinta (con foto)", evento.detalle)

    def test_el_administrador_registra_desde_control_de_calidad_con_base64_sin_prefijo(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.CONTROL_CALIDAD)

        response = self.registrar_novedad(self.admin, foto=base64.b64encode(PNG).decode())

        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(Novedad.objects.get().foto.tipo, "image/png")

    def test_sin_foto_durante_el_proceso_se_rechaza(self):
        for foto in (..., "", None):
            with self.subTest(foto=foto):
                response = self.registrar_novedad(foto=foto)
                self.assertEqual(response.status_code, 400)
                self.assertIn("La fotografia es obligatoria.", response.json()["foto"])
        self.assertSinCambios()

    def test_sin_descripcion_se_rechaza(self):
        response = self.registrar_novedad(descripcion="   ")

        self.assertEqual(response.status_code, 400)
        self.assertIn("La descripcion es obligatoria.", response.json()["descripcion"])
        self.assertSinCambios()

    def test_un_archivo_que_no_es_imagen_o_supera_500_kb_se_rechaza(self):
        casos = {
            data_url(b"%PDF-1.4 no soy imagen", "image/jpeg"): "no es una imagen",
            "esto no es base64!": "base64",
            data_url(b"\xff\xd8\xff" + b"0" * (500 * 1024)): "maximo es 500 KB",
        }
        for foto, motivo in casos.items():
            with self.subTest(motivo=motivo):
                response = self.registrar_novedad(foto=foto)
                self.assertEqual(response.status_code, 400)
                self.assertIn(motivo, response.json()["foto"][0])
        self.assertSinCambios()

    def test_una_foto_de_500_kb_exactos_se_acepta(self):
        foto = data_url(b"\xff\xd8\xff" + b"0" * (500 * 1024 - 3))

        self.assertEqual(self.registrar_novedad(foto=foto).status_code, 201)

    def test_el_operario_no_asignado_y_la_recepcionista_no_pueden_registrarla(self):
        for usuario in (self.otro_operario, self.recepcionista):
            with self.subTest(usuario=usuario.username):
                self.assertEqual(self.registrar_novedad(usuario).status_code, 403)
        self.assertSinCambios()

    def test_solo_se_registra_en_proceso_o_control_de_calidad(self):
        for estado in (Orden.Estado.CLASIFICADA, Orden.Estado.LISTA, Orden.Estado.CON_NOVEDAD):
            Orden.objects.filter(pk=self.orden.pk).update(estado=estado)
            with self.subTest(estado=estado):
                self.assertEqual(self.registrar_novedad().status_code, 400)
        self.assertFalse(Novedad.objects.exists())

    def test_una_prenda_de_otra_orden_se_rechaza(self):
        response = self.registrar_novedad(prenda=999)

        self.assertEqual(response.status_code, 400)
        self.assertSinCambios()

    def test_una_orden_con_novedad_no_avanza_de_estado(self):
        self.registrar_novedad()

        for usuario in (self.operario, self.admin):
            self.client.force_authenticate(usuario)
            response = self.client.post(
                f"/api/ordenes/{self.orden.pk}/estado",
                {"estado": Orden.Estado.CONTROL_CALIDAD},
                format="json",
            )
            self.assertEqual(response.status_code, 400)
            self.assertIn("novedad pendiente", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)

    def test_una_orden_con_novedad_no_se_entrega_ni_se_reasigna(self):
        self.registrar_novedad()
        self.client.force_authenticate(self.admin)

        entrega = self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega",
            {"prendas": [{"prenda": p.pk, "coincide": True} for p in (self.camisa_1, self.camisa_2)]},
            format="json",
        )
        asignacion = self.client.post(
            f"/api/ordenes/{self.orden.pk}/asignacion",
            {"operario": self.otro_operario.pk},
            format="json",
        )

        self.assertEqual((entrega.status_code, asignacion.status_code), (400, 400))
        self.orden.refresh_from_db()
        self.assertEqual(
            (self.orden.estado, self.orden.operario), (Orden.Estado.CON_NOVEDAD, self.operario)
        )

    def test_si_la_base_falla_no_queda_novedad_ni_foto_ni_cambio_de_estado(self):
        with mock.patch(
            "ordenes.serializers.registrar_evento", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR") as logs:
            response = self.registrar_novedad()

        self.assertEqual(response.status_code, 503)
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.assertSinCambios()

    def test_la_foto_la_ven_el_administrador_la_recepcionista_y_el_operario_asignado(self):
        self.registrar_novedad()
        url = f"/api/novedades/{Novedad.objects.get().pk}/foto"

        for usuario in (self.admin, self.recepcionista, self.operario):
            with self.subTest(usuario=usuario.username):
                self.client.force_authenticate(usuario)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "image/jpeg")
                self.assertEqual(response.content, JPEG)

        self.client.force_authenticate(self.otro_operario)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_el_listado_de_novedades_no_incluye_el_contenido_de_la_foto(self):
        self.registrar_novedad()
        self.client.force_authenticate(self.recepcionista)

        novedades = self.client.get(self.url).json()

        self.assertEqual(len(novedades), 1)
        self.assertNotIn("contenido", novedades[0])
        self.assertEqual(novedades[0]["usuario_nombre"], "op")
        self.client.force_authenticate(self.otro_operario)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_en_la_entrega_cada_prenda_que_no_coincide_es_una_novedad_y_hay_un_solo_evento(self):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": "12000", "metodo": "efectivo"},
            format="json",
        )
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)
        eventos_antes = self.orden.historial.count()
        self.client.force_authenticate(self.recepcionista)

        response = self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega",
            {
                "prendas": [
                    {
                        "prenda": self.camisa_1.pk,
                        "resultado": "novedad",
                        "observacion": "Falta un boton",
                        "foto": data_url(PNG),
                    },
                    {
                        "prenda": self.camisa_2.pk,
                        "resultado": "novedad",
                        "observacion": "Otro color",
                        "foto": data_url(JPEG),
                    },
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        self.assertIsNone(self.orden.fecha_entrega)
        novedades = list(Novedad.objects.order_by("id"))
        self.assertEqual(
            [(n.prenda, n.origen, n.estado_anterior, n.foto.tipo) for n in novedades],
            [
                (self.camisa_1, Novedad.Origen.ENTREGA, Orden.Estado.LISTA, "image/png"),
                (self.camisa_2, Novedad.Origen.ENTREGA, Orden.Estado.LISTA, "image/jpeg"),
            ],
        )
        self.assertEqual(self.orden.historial.count(), eventos_antes + 1)
        evento = self.orden.historial.last()
        self.assertEqual((evento.tipo_evento, evento.usuario), (Evento.NOVEDAD, self.recepcionista))
        self.assertIn("detectada en la entrega", evento.detalle)
        self.assertIn("Falta un boton (con foto)", evento.detalle)
        self.assertIn("Otro color (con foto)", evento.detalle)


class DecisionNovedadApiTests(OrdenEnProcesoMixin, APITestCase):
    url_lista = "/api/ordenes/novedades"

    def decidir(self, decision, observacion="Hable con Ana por telefono", usuario=None, **extra):
        self.client.force_authenticate(usuario or self.recepcionista)
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/decision",
            {"decision": decision, "observacion": observacion, **extra},
            format="json",
        )

    def novedad_en_la_entrega(self):
        self.client.force_authenticate(self.recepcionista)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": "12000", "metodo": "efectivo"}, format="json"
        )
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega",
            {
                "prendas": [
                    {
                        "prenda": self.camisa_1.pk,
                        "resultado": "novedad",
                        "observacion": "Falta un boton",
                        "foto": data_url(JPEG),
                    },
                    {"prenda": self.camisa_2.pk, "resultado": "coincide"},
                ]
            },
            format="json",
        )

    def ultimo_evento(self):
        return self.orden.historial.last()

    def test_la_lista_muestra_cada_orden_con_novedad_y_sus_novedades_pendientes(self):
        self.registrar_novedad()
        self.client.force_authenticate(self.admin)

        ordenes = self.client.get(self.url_lista).json()

        self.assertEqual([o["codigo"] for o in ordenes], [self.orden.codigo])
        novedad = ordenes[0]["novedades"][0]
        self.assertEqual(ordenes[0]["operario_nombre"], "op")
        self.assertEqual(
            (novedad["prenda"], novedad["descripcion"], novedad["usuario_nombre"], novedad["origen"]),
            (self.camisa_1.pk, "Mancha de tinta", "op", Novedad.Origen.PROCESO),
        )
        self.assertTrue(novedad["foto_url"] and novedad["creado_en"])

    def test_la_lista_muestra_la_novedad_de_la_entrega_con_foto_y_omite_las_resueltas(self):
        self.novedad_en_la_entrega()
        self.client.force_authenticate(self.recepcionista)

        novedad = self.client.get(self.url_lista).json()[0]["novedades"][0]
        self.assertEqual(novedad["origen"], Novedad.Origen.ENTREGA)
        self.assertTrue(novedad["foto_url"])

        self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)
        self.assertEqual(self.client.get(self.url_lista).json(), [])

    def test_continuar_igual_devuelve_la_orden_al_estado_de_origen(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.CONTROL_CALIDAD)
        self.registrar_novedad()

        response = self.decidir(Novedad.Decision.CONTINUAR)

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CONTROL_CALIDAD)
        novedad = Novedad.objects.get()
        self.assertEqual(
            (novedad.decision, novedad.decidida_por, novedad.decision_observacion),
            (Novedad.Decision.CONTINUAR, self.recepcionista, "Hable con Ana por telefono"),
        )
        self.assertIsNotNone(novedad.decidida_en)
        evento = self.ultimo_evento()
        self.assertEqual(
            (evento.tipo_evento, evento.usuario), (Evento.DECISION_NOVEDAD, self.recepcionista)
        )
        self.assertIn("Continuar igual: Hable con Ana por telefono", evento.detalle)
        self.assertIn("→ Control de calidad", evento.detalle)

    def agregar(self, *servicios, prenda=None, usuario=None):
        prenda = prenda or self.camisa_1
        return self.decidir(
            Novedad.Decision.AGREGAR_SERVICIO,
            "Ana pide lavarla tambien",
            usuario=usuario,
            servicios=[{"prenda": prenda.pk, "servicio": s.pk} for s in servicios],
        )

    def test_agregar_servicio_suma_al_total_y_al_saldo_y_corre_la_fecha_desde_hoy(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.CONTROL_CALIDAD)
        self.registrar_novedad()
        self.orden.refresh_from_db()
        total, abono = self.orden.valor_total, self.orden.abono_requerido

        response = self.agregar(self.lavado, usuario=self.admin)

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        linea = self.camisa_1.servicios.get(tarifa__servicio=self.lavado)
        self.assertEqual(self.orden.valor_total, total + linea.valor_aplicado)
        self.assertEqual(self.orden.saldo_pendiente(), self.orden.valor_total)
        self.assertEqual(self.orden.abono_requerido, abono)
        self.assertEqual(self.orden.estado, Orden.Estado.EN_PROCESO)
        self.assertEqual(
            self.orden.fecha_estimada_entrega, sumar_dias_habiles(timezone.localdate(), 2)
        )
        self.assertEqual(Novedad.objects.get().decision, Novedad.Decision.AGREGAR_SERVICIO)
        detalle = self.ultimo_evento().detalle
        self.assertIn("Agregar servicio: Ana pide lavarla tambien", detalle)
        self.assertIn(f"Nuevo total ${int(self.orden.valor_total)}", detalle)
        self.assertIn("→ En proceso", detalle)

    def test_agregar_servicio_exige_un_servicio_nuevo_para_la_prenda_con_novedad(self):
        self.registrar_novedad()
        casos = {
            "Elige al menos un servicio": self.agregar(),
            "Solo se agregan servicios a la prenda con novedad": self.agregar(
                self.lavado, prenda=self.camisa_2
            ),
            "ya tiene": self.agregar(self.planchado),
        }

        for mensaje, response in casos.items():
            with self.subTest(mensaje=mensaje):
                self.assertEqual(response.status_code, 400)
                self.assertIn(mensaje, str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        self.assertFalse(OrdenServicio.objects.filter(tarifa__servicio=self.lavado).exists())

    def test_la_novedad_del_proceso_ya_no_admite_reprocesar_ni_no_continuar(self):
        self.registrar_novedad()

        for decision in (Novedad.Decision.REPROCESAR, Novedad.Decision.NO_CONTINUAR):
            with self.subTest(decision=decision):
                response = self.decidir(decision)

                self.assertEqual(response.status_code, 400)
                self.assertIn('"Continuar igual", "Agregar servicio"', str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)

    def test_sin_observacion_se_rechaza(self):
        self.registrar_novedad()

        response = self.decidir(Novedad.Decision.CONTINUAR, "  ")

        self.assertEqual(response.status_code, 400)
        self.assertIn("con quien se hablo", response.json()["observacion"][0])
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)

    def test_el_operario_no_registra_la_decision_ni_ve_la_lista(self):
        self.registrar_novedad()

        self.assertEqual(self.decidir(Novedad.Decision.CONTINUAR, usuario=self.operario).status_code, 403)
        self.assertEqual(self.client.get(self.url_lista).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url_lista).status_code, 403)

    def test_sin_novedad_pendiente_se_rechaza(self):
        response = self.decidir(Novedad.Decision.CONTINUAR)

        self.assertEqual(response.status_code, 400)
        self.assertIn("no tiene una novedad pendiente", str(response.json()))
        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.DECISION_NOVEDAD).exists())

    def test_si_la_base_falla_no_cambia_nada(self):
        self.registrar_novedad()

        with mock.patch(
            "ordenes.serializers.registrar_evento", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR") as logs:
            response = self.agregar(self.lavado)

        self.assertEqual(response.status_code, 503)
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        self.assertFalse(OrdenServicio.objects.filter(tarifa__servicio=self.lavado).exists())
        self.assertIsNone(Novedad.objects.get().decision)


class ClasificacionPorConsumoTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # Una prenda de planchado: 6000.
        self.registrar(self.prenda(self.planchado))
        self.orden = Orden.objects.get()
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": "6000", "metodo": "efectivo"}, format="json"
        )
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

    def ordenes_previas(self, estado, cantidad, valor="10000"):
        for _ in range(cantidad):
            orden = Orden.objects.create(cliente=self.cliente, recepcionista=self.recepcionista)
            Orden.objects.filter(pk=orden.pk).update(estado=estado, valor_total=Decimal(valor))

    def entregar(self, coincide=True, **extra):
        prenda = {"prenda": self.orden.prendas.get().pk, "coincide": coincide, **extra}
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega", {"prendas": [prenda]}, format="json"
        )

    def clasificacion(self):
        self.cliente.refresh_from_db()
        return self.cliente.clasificacion

    def test_la_tercera_orden_cerrada_vuelve_frecuente_al_cliente_y_queda_en_el_historial(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 2)

        response = self.entregar()

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.FRECUENTE)
        self.assertIn("Cliente: Ocasional → Frecuente", self.orden.historial.last().detalle)

    def test_las_ordenes_canceladas_o_sin_cerrar_no_cuentan(self):
        self.ordenes_previas(Orden.Estado.CANCELADA, 5, "200000")
        self.ordenes_previas(Orden.Estado.EN_PROCESO, 5, "200000")

        self.entregar()

        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.OCASIONAL)
        self.assertNotIn("Cliente:", self.orden.historial.last().detalle)

    def test_diez_ordenes_cerradas_hacen_vip(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 9, "1000")

        self.entregar()

        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.VIP)

    def test_500_mil_consumidos_hacen_vip_aunque_haya_pocas_ordenes(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 1, "494000")

        self.entregar()

        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.VIP)
        self.assertIn("Cliente: Ocasional → VIP", self.orden.historial.last().detalle)

    def test_cuenta_el_valor_cobrado_con_descuento_y_no_el_subtotal(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 1, "493000")
        Orden.objects.filter(valor_total=Decimal("493000")).update(
            subtotal=Decimal("600000"), descuento=Decimal("107000")
        )

        self.entregar()

        # Cobrado: 493000 + 6000 = 499000, mil por debajo del umbral VIP.
        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.OCASIONAL)

    def test_la_clasificacion_nunca_baja(self):
        Cliente.objects.filter(pk=self.cliente.pk).update(clasificacion=Cliente.Clasificacion.VIP)

        self.entregar()

        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.VIP)

    @override_settings(CLIENTE_FRECUENTE_MIN_ORDENES=1)
    def test_los_umbrales_se_configuran_en_settings(self):
        self.entregar()

        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.FRECUENTE)

    def test_una_entrega_con_novedad_no_reclasifica(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 2)

        response = self.entregar(coincide=False, observacion="Otro color", foto=data_url(JPEG))

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.OCASIONAL)

    def test_si_la_base_falla_no_se_entrega_ni_se_reclasifica(self):
        self.ordenes_previas(Orden.Estado.ENTREGADA, 2)

        with mock.patch(
            "ordenes.views.registrar_evento", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR") as logs:
            response = self.entregar()

        self.assertEqual(response.status_code, 503)
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)
        self.assertEqual(self.clasificacion(), Cliente.Clasificacion.OCASIONAL)


class AvisoOrdenListaTests(OrdenEnProcesoMixin, APITestCase):
    def setUp(self):
        super().setUp()
        Cliente.objects.filter(pk=self.cliente.pk).update(correo="ana@example.com")
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.CONTROL_CALIDAD)

    def cambiar_estado(self, estado):
        self.client.force_authenticate(self.operario)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                f"/api/ordenes/{self.orden.pk}/estado", {"estado": estado}, format="json"
            )

    def pagar(self, monto):
        self.client.force_authenticate(self.recepcionista)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": monto, "metodo": "efectivo"}, format="json"
        )

    def ultimo_aviso(self):
        return self.orden.historial.filter(tipo_evento=Evento.NOTIFICACION).last()

    def test_al_quedar_lista_se_avisa_al_cliente_con_el_saldo_pendiente(self):
        self.pagar("2000")

        response = self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(len(mail.outbox), 1)
        aviso = mail.outbox[0]
        self.assertEqual(aviso.to, ["ana@example.com"])
        self.assertIn(self.orden.codigo, aviso.subject)
        self.assertIn("esta lista para recoger", aviso.body)
        self.assertIn("Saldo pendiente por pagar al recogerla: $10.000.", aviso.body)
        evento = self.ultimo_aviso()
        self.assertIsNone(evento.usuario)
        self.assertEqual(evento.detalle, "Aviso de orden lista enviado a ana@example.com.")

    def test_si_esta_pagada_el_aviso_no_menciona_saldo(self):
        self.pagar("12000")

        self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("Saldo", mail.outbox[0].body)

    def test_si_la_base_falla_no_cambia_el_estado_ni_se_avisa(self):
        with mock.patch(
            "ordenes.views.registrar_evento", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR"):
            response = self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(response.status_code, 503)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CONTROL_CALIDAD)
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(self.ultimo_aviso())

    def test_si_falla_el_correo_la_orden_sigue_lista_y_queda_constancia(self):
        with mock.patch(
            "ordenes.avisos.send_mail", side_effect=RuntimeError("Resend caido")
        ), self.assertLogs("ordenes.avisos", level="ERROR") as logs:
            response = self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(response.status_code, 200)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)
        self.assertIn("Resend caido", "\n".join(logs.output))
        self.assertIn("No se pudo enviar el aviso", self.ultimo_aviso().detalle)

    def test_sin_correo_no_se_envia_y_queda_la_indicacion_de_llamar(self):
        Cliente.objects.filter(pk=self.cliente.pk).update(correo="")

        self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(mail.outbox, [])
        self.assertIn("no tiene correo registrado", self.ultimo_aviso().detalle)

    def test_otros_cambios_de_estado_no_avisan(self):
        self.cambiar_estado(Orden.Estado.EN_PROCESO)

        self.assertEqual(mail.outbox, [])
        self.assertIsNone(self.ultimo_aviso())

    def test_entregar_con_descuento_tras_una_novedad_de_la_entrega_no_vuelve_a_avisar(self):
        self.pagar("12000")
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/api/ordenes/{self.orden.pk}/entrega",
                {
                    "prendas": [
                        {
                            "prenda": self.camisa_1.pk,
                            "resultado": "novedad",
                            "observacion": "Otro color",
                            "foto": data_url(JPEG),
                        },
                        {"prenda": self.camisa_2.pk, "resultado": "coincide"},
                    ]
                },
                format="json",
            )
            novedad = Novedad.objects.get()
            self.client.post(
                f"/api/ordenes/{self.orden.pk}/decision",
                {
                    "decision": "entregar_con_descuento",
                    "observacion": "Ana acepta",
                    "gravedades": [{"novedad": novedad.pk, "gravedad": "leve"}],
                },
                format="json",
            )

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.ENTREGADA)
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(self.ultimo_aviso())

    def test_tras_un_reproceso_avisa_de_nuevo_al_quedar_lista(self):
        self.cambiar_estado(Orden.Estado.EN_PROCESO)
        self.cambiar_estado(Orden.Estado.CONTROL_CALIDAD)
        self.cambiar_estado(Orden.Estado.LISTA)

        self.assertEqual(len(mail.outbox), 1)


class CancelarOrdenApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # 16000 de valor total; abono minimo 4800.
        self.registrar(self.prenda(self.lavado, self.planchado))
        self.orden = Orden.objects.get()
        self.operario = User.objects.create_user(
            username="op1", password="x", rol=User.Rol.OPERARIO, first_name="Luis"
        )
        abrir_turno(self.operario)
        self.admin = User.objects.create_user(
            username="jefe", password="x", rol=User.Rol.ADMINISTRADOR
        )
        self.url = f"/api/ordenes/{self.orden.pk}/cancelacion"

    def cancelar(self, motivo="El cliente se retracto", usuario=None):
        self.client.force_authenticate(usuario or self.recepcionista)
        datos = {} if motivo is None else {"motivo": motivo}
        return self.client.post(self.url, datos, format="json")

    def pagar(self, monto):
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )

    def fijar_estado(self, estado):
        Orden.objects.filter(pk=self.orden.pk).update(estado=estado)

    def eventos(self, tipo):
        return HistorialOrden.objects.filter(orden=self.orden, tipo_evento=tipo)

    def test_la_recepcionista_o_el_administrador_cancelan_antes_de_iniciar_el_servicio(self):
        for usuario in (self.recepcionista, self.admin):
            for estado in Orden.ESTADOS_CANCELABLES:
                with self.subTest(usuario=usuario.username, estado=estado):
                    self.fijar_estado(estado)

                    response = self.cancelar("Orden registrada con error", usuario)

                    self.assertEqual(response.status_code, 200, response.json())
                    self.assertEqual(response.json()["estado"], "Cancelada")
                    self.assertEqual(response.json()["motivo_cancelacion"], "Orden registrada con error")
                    evento = self.eventos(Evento.CANCELACION).last()
                    self.assertEqual(evento.usuario, usuario)
                    self.assertEqual(
                        evento.detalle, f"{estado} → Cancelada. Motivo: Orden registrada con error"
                    )
                    self.assertIsNotNone(evento.fecha)

    def test_sin_pagos_no_registra_devolucion(self):
        self.cancelar()

        self.assertFalse(self.eventos(Evento.DEVOLUCION).exists())

    def test_con_abono_registra_la_devolucion_sin_tocar_los_pagos(self):
        self.pagar("3000")
        self.pagar("2000")
        pagos = list(self.orden.pagos.values_list("id", "monto"))

        response = self.cancelar("El cliente se retracto")

        self.assertEqual(response.status_code, 200, response.json())
        evento = self.eventos(Evento.DEVOLUCION).get()
        self.assertEqual(evento.usuario, self.recepcionista)
        self.assertRegex(
            evento.detalle, r"^\$5000(\.00)? devueltos al cliente\. Motivo: El cliente se retracto$"
        )
        self.assertEqual(list(self.orden.pagos.values_list("id", "monto")), pagos)

    def test_rechaza_la_cancelacion_sin_motivo(self):
        previo = self.orden.historial.count()

        for motivo in (None, "", "   "):
            with self.subTest(motivo=motivo):
                response = self.cancelar(motivo)

                self.assertEqual(response.status_code, 400)
                self.assertIn("motivo", response.json())

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)
        self.assertEqual(self.orden.motivo_cancelacion, "")
        self.assertEqual(self.orden.historial.count(), previo)

    def test_rechaza_cancelar_cuando_el_servicio_ya_inicio(self):
        previo = self.orden.historial.count()

        for estado in (
            Orden.Estado.EN_PROCESO,
            Orden.Estado.CONTROL_CALIDAD,
            Orden.Estado.LISTA,
            Orden.Estado.ENTREGADA,
        ):
            with self.subTest(estado=estado):
                self.fijar_estado(estado)

                response = self.cancelar(usuario=self.admin)

                self.assertEqual(response.status_code, 400)
                self.assertIn("el servicio ya inicio", str(response.json()))
                self.orden.refresh_from_db()
                self.assertEqual(self.orden.estado, estado)

        self.assertEqual(self.orden.historial.count(), previo)

    def test_una_orden_cancelada_no_se_reactiva_asigna_avanza_amplia_ni_cobra(self):
        self.pagar("4800")
        self.cancelar()
        previo = self.orden.historial.count()
        self.client.force_authenticate(self.admin)
        base = f"/api/ordenes/{self.orden.pk}"
        prenda = self.orden.prendas.first()

        intentos = {
            "cancelar de nuevo": (self.url, {"motivo": "Otra vez"}),
            "reactivar": (f"{base}/estado", {"estado": "Recibida"}),
            "avanzar": (f"{base}/estado", {"estado": "Clasificada"}),
            "asignar": (f"{base}/asignacion", {"operario": self.operario.pk}),
            "agregar prenda": (f"{base}/prendas", self.prenda(self.lavado)),
            "agregar servicio": (
                f"{base}/prendas/{prenda.pk}/servicios",
                {"servicio": self.lavado.pk},
            ),
            "registrar pago": (f"{base}/pagos", {"monto": "1000", "metodo": "efectivo"}),
        }
        for accion, (url, datos) in intentos.items():
            with self.subTest(accion=accion):
                response = self.client.post(url, datos, format="json")

                self.assertEqual(response.status_code, 400, response.json())
                self.assertIn("cancelada", str(response.json()))

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CANCELADA)
        self.assertIsNone(self.orden.operario)
        self.assertEqual(self.orden.total_pagado(), Decimal("4800"))
        self.assertEqual(self.orden.historial.count(), previo)

    def test_la_orden_asignada_sale_de_la_bandeja_del_operario(self):
        self.pagar("4800")
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/asignacion",
            {"operario": self.operario.pk},
            format="json",
        )

        self.cancelar()

        self.orden.refresh_from_db()
        self.assertIsNone(self.orden.operario)
        self.assertIn("Sale de la bandeja de Luis", self.eventos(Evento.CANCELACION).get().detalle)
        self.client.force_authenticate(self.operario)
        self.assertEqual(self.client.get("/api/ordenes/bandeja").json(), [])

    def test_el_operario_recibe_403_al_cancelar(self):
        response = self.cancelar(usuario=self.operario)

        self.assertEqual(response.status_code, 403)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)

    def test_la_orden_cancelada_sigue_en_el_historial_del_cliente(self):
        self.cancelar()

        response = self.client.get("/api/ordenes")

        self.assertEqual([o["estado"] for o in response.json()], ["Cancelada"])
        self.assertEqual(self.orden.historial.first().tipo_evento, Evento.CREACION)


class CancelarOrdenConNovedadApiTests(OrdenEnProcesoMixin, APITestCase):
    def decidir(self, decision):
        self.client.force_authenticate(self.recepcionista)
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/decision",
            {"decision": decision, "observacion": "Hable con Ana por telefono"},
            format="json",
        )

    def cancelar(self, usuario=None):
        self.client.force_authenticate(usuario or self.recepcionista)
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/cancelacion",
            {"motivo": "El cliente no acepta la prenda manchada"},
            format="json",
        )

    def test_se_cancela_la_orden_con_novedad_que_el_cliente_decidio_no_continuar(self):
        self.client.force_authenticate(self.recepcionista)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": "5000", "metodo": "efectivo"}, format="json"
        )
        self.registrar_novedad()
        # "No continuar" ya no se ofrece, pero las ordenes que lo registraron antes siguen cancelables.
        Novedad.objects.filter(orden=self.orden).update(decision=Novedad.Decision.NO_CONTINUAR)

        for usuario in (self.recepcionista, self.admin):
            with self.subTest(usuario=usuario.username):
                Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.CON_NOVEDAD)

                response = self.cancelar(usuario)

                self.assertEqual(response.status_code, 200, response.json())
                self.assertEqual(response.json()["estado"], "Cancelada")
                cancelacion = self.orden.historial.filter(tipo_evento=Evento.CANCELACION).last()
                self.assertEqual(cancelacion.usuario, usuario)
                self.assertEqual(
                    cancelacion.detalle,
                    "Con novedad → Cancelada. Motivo: El cliente no acepta la prenda manchada"
                    ". Sale de la bandeja de op",
                )
                devolucion = self.orden.historial.filter(tipo_evento=Evento.DEVOLUCION).last()
                self.assertRegex(devolucion.detalle, r"^\$5000(\.00)? devueltos al cliente\.")
                Orden.objects.filter(pk=self.orden.pk).update(operario=self.operario)

        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/api/ordenes/novedades").json(), [])

    def test_rechaza_cancelar_la_orden_con_novedad_sin_decision(self):
        self.registrar_novedad()

        response = self.cancelar()

        self.assertEqual(response.status_code, 400)
        self.assertIn("el servicio ya inicio", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.CANCELACION).exists())

    def test_rechaza_cancelar_si_el_cliente_decidio_continuar(self):
        self.registrar_novedad()
        self.decidir(Novedad.Decision.CONTINUAR)

        response = self.cancelar()

        self.assertEqual(response.status_code, 400)
        self.assertIn("el servicio ya inicio", str(response.json()))

        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.CANCELACION).exists())


def hora(dia, hora_bogota):
    """Momento del 2026-11-<dia> a la hora indicada de Bogota (UTC-5)."""
    return datetime(2026, 11, dia, hora_bogota + 5, tzinfo=dt_timezone.utc)


ETAPAS_PUBLICAS = [
    "Recibida",
    "Clasificada",
    "En proceso",
    "Control de calidad",
    "Lista para entrega",
    "Pagada",
    "Entregada",
]


class ConsultaPublicaApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.orden = crear_orden(codigo="SW-ABCD2345")

    def consultar(self, codigo="SW-ABCD2345"):
        return self.client.get(f"/api/ordenes/consulta/{codigo}")

    def fijar(self, estado, fecha=date(2026, 11, 3)):
        Orden.objects.filter(pk=self.orden.pk).update(estado=estado, fecha_estimada_entrega=fecha)

    def test_sin_sesion_ve_el_estado_y_la_fecha_estimada(self):
        self.fijar(Orden.Estado.RECIBIDA)

        response = self.consultar()

        self.assertEqual(response.status_code, 200)
        datos = response.json()
        # Recibida: la fecha la calcula la regla interna, no la guardada en la orden.
        self.assertEqual(
            (datos["codigo"], datos["estado"], datos["fecha_estimada_entrega"]),
            ("SW-ABCD2345", "Recibida", sumar_dias_habiles(timezone.localdate(), 2).isoformat()),
        )

    def test_en_espera_se_muestra_sin_fecha_estimada(self):
        datos = self.consultar().json()

        self.assertEqual(datos["estado"], "En espera")
        self.assertIsNone(datos["fecha_estimada_entrega"])

    def test_la_orden_cancelada_se_muestra_como_cancelada(self):
        self.fijar(Orden.Estado.CANCELADA)

        self.assertEqual(self.consultar().json()["estado"], "Cancelada")

    def test_un_codigo_inexistente_responde_404_con_mensaje(self):
        response = self.consultar("SW-ZZZZ9999")

        self.assertEqual(response.status_code, 404)
        self.assertIn("No encontramos una orden con ese codigo", response.json()["detail"])

    def test_no_expone_datos_del_cliente_ni_montos(self):
        Orden.objects.filter(pk=self.orden.pk).update(valor_total=Decimal("16000"))

        datos = self.consultar().json()

        self.assertEqual(
            set(datos),
            {
                "codigo",
                "estado",
                "fecha_estimada_entrega",
                "etapa_actual",
                "etapas",
                "con_novedad",
                "cancelada",
                "fecha_cancelacion",
                "eventos",
                "calificacion",
            },
        )
        pago = next(e for e in datos["etapas"] if e["etapa"] == "Pagada")
        self.assertEqual(set(pago), {"etapa", "fecha", "estado_pago", "abonado", "total"})
        otras = [e for e in datos["etapas"] if e["etapa"] != "Pagada"]
        self.assertEqual({tuple(e) for e in otras}, {("etapa", "fecha")})
        sin_pago = {**datos, "etapas": otras}
        self.assertNotIn("Ana Gomez", str(datos))
        self.assertNotIn("16000", str(sin_pago))
        self.assertNotIn(str(self.orden.pk), str(sin_pago).replace("SW-ABCD2345", ""))

    # Orden recorrida por la API, con la hora de cada paso fija.
    def en(self, momento, metodo, url, datos):
        with mock.patch("django.utils.timezone.now", return_value=momento):
            response = getattr(self.client, metodo)(url, datos, format="json")
        self.assertIn(response.status_code, (200, 201), response.content[:300])
        return response

    def recorrer(self, *hasta):
        self.cliente = self.orden.cliente
        self.camisa = TipoPrenda.objects.create(nombre="Camisa")
        facil = NivelDificultad.objects.create(nombre="Facil", factor=Decimal("1.00"))
        self.algodon = Material.objects.create(nombre="Algodon", nivel_dificultad=facil)
        self.planchado = Servicio.objects.create(nombre="Planchado")
        self.lavado = Servicio.objects.create(nombre="Lavado")
        self.tarifa(self.camisa, self.planchado, "6000")
        self.tarifa(self.camisa, self.lavado, "4000")
        self.operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        abrir_turno(self.operario)
        admin = User.objects.create_user(username="admin", password="x", rol=User.Rol.ADMINISTRADOR)
        self.client.force_authenticate(admin)
        orden = self.en(hora(10, 8), "post", "/api/ordenes", {
            "cliente": self.cliente.pk,
            "prendas": [{"tipo_prenda": self.camisa.pk, "material": self.algodon.pk, "cantidad": 1,
                         "peso": "1", "servicios": [self.planchado.pk]}],
        }).json()
        self.url = f"/api/ordenes/{orden['id']}"
        self.codigo = orden["codigo"]
        pasos = {
            "abono": (hora(10, 9), "post", "/pagos", {"monto": "1800", "metodo": "efectivo"}),
            "clasificar": (hora(10, 10), "post", "/estado", {"estado": "Clasificada"}),
            "asignar": (hora(10, 11), "post", "/asignacion", {"operario": self.operario.pk}),
            "procesar": (hora(10, 12), "post", "/estado", {"estado": "En proceso"}),
            "calidad": (hora(11, 9), "post", "/estado", {"estado": "Control de calidad"}),
            "reprocesar": (hora(11, 10), "post", "/estado", {"estado": "En proceso"}),
            "calidad2": (hora(11, 12), "post", "/estado", {"estado": "Control de calidad"}),
            "lista": (hora(11, 15), "post", "/estado", {"estado": "Lista para entrega"}),
            "saldo": (hora(11, 16), "post", "/pagos", {"monto": "4200", "metodo": "tarjeta"}),
            "entregar": (hora(12, 17), "post", "/entrega", None),
            "cancelar": (hora(10, 11), "post", "/cancelacion", {"motivo": "El cliente se retracto"}),
        }
        for paso in hasta:
            momento, metodo, ruta, datos = pasos[paso]
            if paso == "entregar":
                prenda = self.client.get(self.url).json()["detalle_prendas"][0]["id"]
                datos = {"prendas": [{"prenda": prenda, "resultado": "coincide"}]}
            self.en(momento, metodo, self.url + ruta, datos)
        self.client.force_authenticate(None)
        return self.consultar(self.codigo).json()

    def novedad_y_decision(self, decision, **extra):
        prenda = Prenda.objects.get(orden__codigo=self.codigo)
        self.client.force_authenticate(self.operario)
        self.en(hora(11, 10), "post", self.url + "/novedades",
                {"prenda": prenda.pk, "descripcion": "Mancha de tinta", "foto": data_url(JPEG)})
        self.client.force_authenticate(User.objects.get(username="admin"))
        if decision == "agregar_servicio":
            extra["servicios"] = [{"prenda": prenda.pk, "servicio": self.lavado.pk}]
        self.en(hora(11, 11), "post", self.url + "/decision",
                {"decision": decision, "observacion": "Hable con Ana por telefono", **extra})
        self.client.force_authenticate(None)
        return self.consultar(self.codigo).json()

    def etiquetas(self, datos):
        return [e["etiqueta"] for e in datos["eventos"]]

    def fechas(self, datos):
        self.assertEqual([e["etapa"] for e in datos["etapas"]], ETAPAS_PUBLICAS)
        return {e["etapa"]: e["fecha"] for e in datos["etapas"]}

    def test_la_orden_recien_creada_no_tiene_etapas_cumplidas(self):
        datos = self.recorrer()

        self.assertEqual(datos["estado"], "En espera")
        self.assertIsNone(datos["etapa_actual"])
        self.assertEqual(set(self.fechas(datos).values()), {None})
        self.assertEqual((datos["con_novedad"], datos["cancelada"], datos["fecha_cancelacion"]), (False, False, None))

    def test_cada_etapa_lleva_la_fecha_y_hora_en_que_la_orden_entro_a_ella(self):
        datos = self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad")

        self.assertEqual(datos["etapa_actual"], "Control de calidad")
        self.assertEqual(
            self.fechas(datos),
            {
                "Recibida": "2026-11-10T09:00:00-05:00",
                "Clasificada": "2026-11-10T10:00:00-05:00",
                "En proceso": "2026-11-10T12:00:00-05:00",
                "Control de calidad": "2026-11-11T09:00:00-05:00",
                "Lista para entrega": None,
                "Pagada": "2026-11-10T09:00:00-05:00",
                "Entregada": None,
            },
        )

    def test_la_orden_pagada_y_entregada_completa_la_linea(self):
        datos = self.recorrer(
            "abono", "clasificar", "asignar", "procesar", "calidad", "lista", "saldo", "entregar"
        )

        fechas = self.fechas(datos)
        self.assertEqual(datos["etapa_actual"], "Entregada")
        self.assertNotIn(None, fechas.values())
        self.assertEqual(fechas["Pagada"], "2026-11-11T16:00:00-05:00")
        self.assertEqual(fechas["Entregada"], "2026-11-12T17:00:00-05:00")

    def pago(self, datos):
        return next(e for e in datos["etapas"] if e["etapa"] == "Pagada")

    def test_sin_pagos_la_etapa_de_pago_queda_pendiente(self):
        pago = self.pago(self.recorrer())

        self.assertEqual(
            (pago["estado_pago"], pago["fecha"], pago["abonado"], pago["total"]), ("pendiente", None, 0, 6000)
        )

    def test_un_abono_deja_el_pago_parcial_con_la_fecha_del_abono(self):
        datos = self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad", "lista")

        self.assertEqual(
            self.pago(datos),
            {"etapa": "Pagada", "fecha": "2026-11-10T09:00:00-05:00", "estado_pago": "parcial",
             "abonado": 1800, "total": 6000},
        )
        self.assertEqual(self.fechas(datos)["Lista para entrega"], "2026-11-11T15:00:00-05:00")

    def test_varios_abonos_que_no_alcanzan_siguen_parciales_con_la_fecha_del_ultimo(self):
        self.recorrer("abono")
        self.client.force_authenticate(User.objects.get(username="admin"))
        self.en(hora(10, 14), "post", self.url + "/pagos", {"monto": "1000", "metodo": "transferencia"})
        self.client.force_authenticate(None)

        pago = self.pago(self.consultar(self.codigo).json())

        self.assertEqual(
            (pago["estado_pago"], pago["abonado"], pago["fecha"]), ("parcial", 2800, "2026-11-10T14:00:00-05:00")
        )

    def test_un_pago_unico_completo(self):
        self.recorrer()
        self.client.force_authenticate(User.objects.get(username="admin"))
        self.en(hora(10, 9), "post", self.url + "/pagos", {"monto": "6000", "metodo": "efectivo"})
        self.client.force_authenticate(None)

        pago = self.pago(self.consultar(self.codigo).json())

        self.assertEqual(
            (pago["estado_pago"], pago["abonado"], pago["total"], pago["fecha"]),
            ("completo", 6000, 6000, "2026-11-10T09:00:00-05:00"),
        )

    def test_los_abonos_que_completan_el_total_toman_la_fecha_del_que_lo_completo(self):
        pago = self.pago(self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad", "lista", "saldo"))

        self.assertEqual(
            (pago["estado_pago"], pago["abonado"], pago["fecha"]), ("completo", 6000, "2026-11-11T16:00:00-05:00")
        )

    def test_el_total_es_lo_que_realmente_se_cobra_con_descuentos(self):
        ReglaDescuento.objects.create(
            nombre="10%", tipo="porcentaje", valor=Decimal("10"), vigente_desde=date(2020, 1, 1)
        )
        self.recorrer("abono")
        self.client.force_authenticate(User.objects.get(username="admin"))
        self.en(hora(10, 15), "post", self.url + "/pagos", {"monto": "3600", "metodo": "tarjeta"})
        self.client.force_authenticate(None)

        pago = self.pago(self.consultar(self.codigo).json())

        self.assertEqual(
            (pago["estado_pago"], pago["abonado"], pago["total"], pago["fecha"]),
            ("completo", 5400, 5400, "2026-11-10T15:00:00-05:00"),
        )

    def test_la_etapa_de_pago_no_trae_metodos_ni_datos_internos(self):
        self.recorrer("abono")
        self.client.force_authenticate(User.objects.get(username="admin"))
        self.en(hora(10, 14), "post", self.url + "/pagos", {"monto": "1000", "metodo": "transferencia"})
        self.client.force_authenticate(None)
        texto = str(self.consultar(self.codigo).json()).lower()

        for interno in ("metodo", "efectivo", "transferencia", "usuario", "admin", "referencia", "nota", "'id'"):
            with self.subTest(interno=interno):
                self.assertNotIn(interno, texto)

    def test_con_reproceso_se_muestra_la_ultima_entrada_y_lo_posterior_vuelve_a_pendiente(self):
        datos = self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad", "reprocesar")

        fechas = self.fechas(datos)
        self.assertEqual(datos["etapa_actual"], "En proceso")
        self.assertEqual(fechas["En proceso"], "2026-11-11T10:00:00-05:00")
        self.assertIsNone(fechas["Control de calidad"])
        self.assertEqual(fechas["Clasificada"], "2026-11-10T10:00:00-05:00")
        self.assertEqual(
            self.etiquetas(datos),
            ["Orden recibida", "Prendas clasificadas", "En proceso", "En control de calidad", "Volvio a proceso"],
        )
        self.assertEqual(datos["eventos"][-1]["fecha"], "2026-11-11T10:00:00-05:00")

    def test_la_orden_entregada_tras_un_reproceso_completa_la_linea_con_las_ultimas_fechas(self):
        datos = self.recorrer(
            "abono", "clasificar", "asignar", "procesar", "calidad", "reprocesar", "calidad2",
            "lista", "saldo", "entregar",
        )

        fechas = self.fechas(datos)
        self.assertNotIn(None, fechas.values())
        self.assertEqual(fechas["En proceso"], "2026-11-11T10:00:00-05:00")
        self.assertEqual(fechas["Control de calidad"], "2026-11-11T12:00:00-05:00")
        self.assertIn("Volvio a proceso", self.etiquetas(datos))
        self.assertEqual(self.etiquetas(datos)[-1], "Entregada")

    def test_reprocesar_desde_la_entrega_deja_pendiente_lo_posterior_a_en_proceso(self):
        self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad", "lista", "saldo")
        self.client.force_authenticate(User.objects.get(username="admin"))
        prenda = Prenda.objects.get(orden__codigo=self.codigo)
        self.en(hora(12, 9), "post", self.url + "/entrega", {"prendas": [
            {"prenda": prenda.pk, "resultado": "novedad", "observacion": "Boton suelto", "foto": data_url(JPEG)},
        ]})
        self.en(hora(12, 10), "post", self.url + "/decision", {
            "decision": "reprocesar_con_descuento", "observacion": "Ana pide rehacerla", "operario": self.operario.pk,
        })
        self.client.force_authenticate(None)

        datos = self.consultar(self.codigo).json()

        fechas = self.fechas(datos)
        self.assertEqual(datos["etapa_actual"], "En proceso")
        self.assertEqual(fechas["En proceso"], "2026-11-12T10:00:00-05:00")
        for etapa in ("Control de calidad", "Lista para entrega", "Entregada"):
            self.assertIsNone(fechas[etapa], etapa)
        self.assertEqual(self.etiquetas(datos)[-2:], ["Novedad en una prenda", "Volvio a proceso"])

    def test_la_novedad_con_decision_continuar_devuelve_la_orden_a_su_etapa(self):
        self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad")

        datos = self.novedad_y_decision("continuar")

        fechas = self.fechas(datos)
        self.assertEqual((datos["estado"], datos["con_novedad"]), ("Control de calidad", False))
        self.assertEqual(datos["etapa_actual"], "Control de calidad")
        self.assertEqual(fechas["Control de calidad"], "2026-11-11T11:00:00-05:00")
        self.assertEqual(self.etiquetas(datos)[-2:], ["Novedad en una prenda", "En control de calidad"])

    def test_la_novedad_con_agregar_servicio_vuelve_a_proceso_y_deja_pendiente_lo_posterior(self):
        self.recorrer("abono", "clasificar", "asignar", "procesar", "calidad")

        datos = self.novedad_y_decision("agregar_servicio")

        fechas = self.fechas(datos)
        self.assertEqual(datos["etapa_actual"], "En proceso")
        self.assertEqual(fechas["En proceso"], "2026-11-11T11:00:00-05:00")
        self.assertIsNone(fechas["Control de calidad"])
        # El servicio agregado sube el total: lo abonado queda como pago parcial.
        self.assertEqual(self.pago(datos)["estado_pago"], "parcial")
        self.assertEqual(self.etiquetas(datos)[-2:], ["Novedad en una prenda", "Volvio a proceso"])

    def test_la_orden_cancelada_marca_la_cancelacion_y_conserva_lo_cumplido(self):
        datos = self.recorrer("abono", "cancelar")

        fechas = self.fechas(datos)
        self.assertEqual((datos["estado"], datos["cancelada"]), ("Cancelada", True))
        self.assertEqual(datos["fecha_cancelacion"], "2026-11-10T11:00:00-05:00")
        self.assertEqual(datos["etapa_actual"], "Recibida")
        self.assertEqual(fechas["Recibida"], "2026-11-10T09:00:00-05:00")
        self.assertIsNone(fechas["Clasificada"])

    def test_la_orden_con_novedad_mantiene_la_etapa_en_que_estaba(self):
        self.recorrer("abono", "clasificar", "asignar", "procesar")
        self.client.force_authenticate(self.operario)
        prenda = Prenda.objects.get(orden__codigo=self.codigo)
        self.en(hora(11, 8), "post", self.url + "/novedades",
                {"prenda": prenda.pk, "descripcion": "Mancha", "foto": data_url(JPEG)})
        self.client.force_authenticate(None)

        datos = self.consultar(self.codigo).json()

        self.assertEqual((datos["estado"], datos["con_novedad"]), ("Con novedad", True))
        self.assertEqual(datos["etapa_actual"], "En proceso")
        self.assertEqual(self.fechas(datos)["En proceso"], "2026-11-10T12:00:00-05:00")

    def test_la_respuesta_publica_no_trae_usuarios_montos_ni_ids(self):
        datos = self.recorrer("abono", "clasificar", "asignar", "procesar")
        texto = str(datos)

        # Los montos solo van en la etapa de pago (estado_pago, abonado, total).
        sin_pago = str({**datos, "etapas": [e for e in datos["etapas"] if e["etapa"] != "Pagada"]})
        for interno in ("Ana Gomez", "admin", "op", "recepcion", "1800", "6000", "efectivo"):
            with self.subTest(interno=interno):
                self.assertNotIn(interno, sin_pago.replace("En proceso", "").replace(self.codigo, ""))
        self.assertNotIn("efectivo", texto)

    def test_la_respuesta_publica_no_trae_observaciones_ni_motivos(self):
        self.recorrer("abono", "clasificar", "asignar", "procesar")
        texto = str(self.novedad_y_decision("agregar_servicio"))

        for interno in ("Mancha", "Hable con Ana", "Lavado", "4000", "Servicios agregados"):
            with self.subTest(interno=interno):
                self.assertNotIn(interno, texto)

    def test_la_cancelacion_no_muestra_el_motivo(self):
        texto = str(self.recorrer("abono", "cancelar"))

        self.assertNotIn("retracto", texto)

    def test_cualquier_rol_puede_consultar(self):
        for rol in User.Rol.values:
            with self.subTest(rol=rol):
                self.client.force_authenticate(
                    User.objects.create_user(username=f"u-{rol}", password="x", rol=rol)
                )
                self.assertEqual(self.consultar().status_code, 200)


class EntregaEnMostradorMixin(OrdenEnProcesoMixin):
    """Dos camisas de planchado de 6000 cada una, listas para entregar."""

    def lista_para_entregar(self, pago="12000"):
        self.client.force_authenticate(self.recepcionista)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": pago, "metodo": "efectivo"}, format="json"
        )
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

    def entregar(self, *verificaciones):
        self.client.force_authenticate(self.recepcionista)
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega", {"prendas": list(verificaciones)}, format="json"
        )

    def coincide(self, prenda):
        return {"prenda": prenda.pk, "resultado": "coincide"}

    def novedad(self, prenda, **extra):
        return {
            "prenda": prenda.pk,
            "resultado": "novedad",
            "observacion": "Costura desviada en el puno",
            "foto": data_url(JPEG),
            **extra,
        }

    def dano(self, prenda, **extra):
        return {
            "prenda": prenda.pk,
            "resultado": "dano",
            "observacion": "Quemada con la plancha",
            "foto": data_url(JPEG),
            "valor_unitario_declarado": "120000",
            **extra,
        }

    def perdida(self, prenda, **extra):
        return {
            "prenda": prenda.pk,
            "resultado": "perdida",
            "observacion": "No aparece en la bodega",
            "valor_unitario_declarado": "80000",
            **extra,
        }

    def decidir(self, decision, usuario=None, **extra):
        self.client.force_authenticate(usuario or self.recepcionista)
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/decision",
            {"decision": decision, "observacion": "Ana esta en el mostrador", **extra},
            format="json",
        )

    def de_nuevo_lista(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

    def eventos(self, tipo):
        return self.orden.historial.filter(tipo_evento=tipo)


class EntregaConDanoOPerdidaTests(EntregaEnMostradorMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.lista_para_entregar()

    def test_el_dano_descuenta_el_servicio_de_la_prenda_y_se_entrega_el_resto(self):
        response = self.entregar(self.dano(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(
            (self.orden.estado, self.orden.descuento_dano, self.orden.valor_total),
            (Orden.Estado.ENTREGADA, Decimal("6000"), Decimal("6000")),
        )
        dano = DanoPrenda.objects.get()
        self.assertEqual(
            (dano.prenda, dano.tipo, dano.valor_declarado, dano.valor_servicio, dano.estado),
            (self.camisa_1, DanoPrenda.Tipo.DANO, Decimal("120000"), Decimal("6000"), "pendiente"),
        )
        self.assertEqual((dano.operario, dano.creado_por), (self.operario, self.recepcionista))
        self.assertEqual(dano.foto.tipo, "image/jpeg")
        registro = self.eventos(Evento.DANO_PRENDA).get()
        self.assertIn("Daño de 1 de 1 x Camisa · Algodon: Quemada con la plancha", registro.detalle)
        self.assertIn(
            "valor declarado $120000.00 por unidad, $120000.00 a pagar al cliente. Operario: op",
            registro.detalle,
        )
        self.assertIn("2 prendas verificadas, 1 con daño o pérdida", self.eventos(Evento.ENTREGA).get().detalle)
        self.assertIn("$6000.00 devueltos al cliente", self.eventos(Evento.DEVOLUCION).get().detalle)
        self.assertEqual(self.orden.total_pagado(), Decimal("12000"))

    def tres_unidades_en_la_camisa_1(self, precio_unitario="6000"):
        """La camisa_1 pasa a ser una linea de 3 unidades y se paga la diferencia."""
        Prenda.objects.filter(pk=self.camisa_1.pk).update(cantidad=3)
        self.camisa_1.servicios.update(valor_aplicado=Decimal(precio_unitario) * 3)
        self.orden.refresh_from_db()
        self.orden.recalcular()
        self.orden.save()
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": str(self.orden.valor_total - Decimal("12000")), "metodo": "efectivo"},
            format="json",
        )

    def test_la_perdida_de_una_unidad_solo_deja_de_cobrar_esa_unidad(self):
        self.tres_unidades_en_la_camisa_1(precio_unitario="18000")

        response = self.entregar(
            self.perdida(self.camisa_1, cantidad_afectada=1, valor_unitario_declarado="25000"),
            self.coincide(self.camisa_2),
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(
            (self.orden.estado, self.orden.descuento_dano, self.orden.valor_total),
            (Orden.Estado.ENTREGADA, Decimal("18000"), Decimal("42000")),
        )
        dano = DanoPrenda.objects.get()
        self.assertEqual(
            (dano.cantidad_afectada, dano.valor_servicio, dano.valor_unitario_declarado, dano.valor_declarado),
            (1, Decimal("18000"), Decimal("25000"), Decimal("25000")),
        )
        self.assertIn("Pérdida de 1 de 3 x Camisa · Algodon", self.eventos(Evento.DANO_PRENDA).get().detalle)
        self.assertIn("$18000.00 devueltos al cliente", self.eventos(Evento.DEVOLUCION).get().detalle)
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.puntos, 42)
        prenda = next(p for p in response.json()["detalle_prendas"] if p["id"] == self.camisa_1.pk)
        self.assertEqual(
            (
                prenda["dano"],
                prenda["dano_cantidad"],
                prenda["dano_valor_unitario_declarado"],
                prenda["dano_valor_declarado"],
            ),
            ("perdida", 1, "25000.00", "25000.00"),
        )

    def test_sin_cantidad_afectada_se_toma_la_linea_completa_y_se_debe_el_valor_de_cada_unidad(self):
        self.tres_unidades_en_la_camisa_1()

        response = self.entregar(self.perdida(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        dano = DanoPrenda.objects.get()
        self.assertEqual(
            (dano.cantidad_afectada, dano.valor_servicio, dano.valor_declarado),
            (3, Decimal("18000"), Decimal("240000")),
        )

    def test_el_total_que_se_le_debe_al_cliente_lo_calcula_el_backend(self):
        self.tres_unidades_en_la_camisa_1()

        response = self.entregar(
            self.perdida(
                self.camisa_1, cantidad_afectada=2, valor_unitario_declarado="25000", valor_declarado="999999"
            ),
            self.coincide(self.camisa_2),
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(DanoPrenda.objects.get().valor_declarado, Decimal("50000"))

    def test_la_cantidad_afectada_no_supera_la_de_la_linea(self):
        self.tres_unidades_en_la_camisa_1()

        for cantidad in (0, 4):
            with self.subTest(cantidad=cantidad):
                response = self.entregar(
                    self.perdida(self.camisa_1, cantidad_afectada=cantidad), self.coincide(self.camisa_2)
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn("cantidad_afectada", str(response.json()))
        self.assertFalse(DanoPrenda.objects.exists())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)

    def test_el_dano_exige_observacion_foto_y_valor(self):
        for campo, incompleto in (
            ("observacion", {"observacion": "  "}),
            ("foto", {"foto": None}),
            ("valor_unitario_declarado", {"valor_unitario_declarado": None}),
            ("valor_unitario_declarado", {"valor_unitario_declarado": "0"}),
            ("valor_unitario_declarado", {"valor_unitario_declarado": "-5000"}),
        ):
            with self.subTest(incompleto=incompleto):
                response = self.entregar(
                    self.dano(self.camisa_1, **incompleto), self.coincide(self.camisa_2)
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn(campo, str(response.json()))
        self.assertFalse(DanoPrenda.objects.exists())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)

    def test_la_perdida_exige_descripcion_y_valor_y_no_lleva_foto(self):
        for incompleta in ({"observacion": ""}, {"valor_unitario_declarado": None}, {"foto": data_url(JPEG)}):
            with self.subTest(incompleta=incompleta):
                response = self.entregar(
                    self.perdida(self.camisa_1, **incompleta), self.coincide(self.camisa_2)
                )

                self.assertEqual(response.status_code, 400)
        self.assertFalse(DanoPrenda.objects.exists())

        response = self.entregar(self.perdida(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        perdida = DanoPrenda.objects.get()
        self.assertEqual((perdida.tipo, perdida.valor_declarado), ("perdida", Decimal("80000")))
        self.assertFalse(hasattr(perdida, "foto"))
        self.assertIn("Pérdida de 1 de 1 x Camisa", self.eventos(Evento.DANO_PRENDA).get().detalle)

    def test_el_detalle_de_la_orden_marca_la_prenda_danada(self):
        self.entregar(self.dano(self.camisa_1), self.coincide(self.camisa_2))

        orden = self.client.get(f"/api/ordenes/{self.orden.pk}").json()

        self.assertEqual([p["dano"] for p in orden["detalle_prendas"]], ["dano", None])
        self.assertEqual((orden["descuento_dano"], orden["valor_total"]), ("6000.00", "6000.00"))

    def test_un_dano_junto_a_una_novedad_deja_la_prenda_danada_fuera_del_reproceso(self):
        response = self.entregar(self.dano(self.camisa_1), self.novedad(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)
        self.assertEqual(DanoPrenda.objects.get().prenda, self.camisa_1)

        self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)

        self.client.force_authenticate(self.operario)
        bandeja = self.client.get("/api/ordenes/bandeja").json()
        self.assertEqual([p["id"] for p in bandeja[0]["prendas"]], [self.camisa_2.pk])

        self.de_nuevo_lista()
        con_la_danada = self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))
        self.assertEqual(con_la_danada.status_code, 400)

        response = self.entregar(self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        # 12000 - 6000 del servicio danado - 2000 de descuento por reproceso.
        self.assertEqual((self.orden.estado, self.orden.valor_total), (Orden.Estado.ENTREGADA, Decimal("4000")))
        self.assertIn("$8000.00 devueltos al cliente", self.eventos(Evento.DEVOLUCION).get().detalle)

    def test_el_operario_no_registra_danos(self):
        self.client.force_authenticate(self.operario)

        response = self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega",
            {"prendas": [self.dano(self.camisa_1), self.coincide(self.camisa_2)]},
            format="json",
        )

        self.assertEqual(response.status_code, 403)


class EntregaConDanoYPagoIncompletoTests(EntregaEnMostradorMixin, APITestCase):
    def test_si_el_pago_no_cubre_el_nuevo_total_no_se_registra_nada(self):
        self.lista_para_entregar(pago="4000")

        response = self.entregar(self.dano(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 400)
        self.assertIn("saldo pendiente $2000.00", str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual((self.orden.estado, self.orden.descuento_dano), (Orden.Estado.LISTA, 0))
        self.assertFalse(DanoPrenda.objects.exists())


class DecisionConDescuentoTests(EntregaEnMostradorMixin, APITestCase):
    def con_novedad_en_la_entrega(self, pago="12000"):
        self.lista_para_entregar(pago)
        self.entregar(self.novedad(self.camisa_1), self.coincide(self.camisa_2))
        return Novedad.objects.filter(prenda=self.camisa_1).last()

    def test_entregar_con_descuento_aplica_el_porcentaje_de_la_gravedad_y_entrega(self):
        novedad = self.con_novedad_en_la_entrega()

        response = self.decidir(
            Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            gravedades=[{"novedad": novedad.pk, "gravedad": "moderada"}],
        )

        self.assertEqual(response.status_code, 200, response.json())
        novedad.refresh_from_db()
        self.assertEqual(
            (novedad.decision, novedad.gravedad, novedad.porcentaje_descuento, novedad.monto_descuento),
            (Novedad.Decision.ENTREGAR_CON_DESCUENTO, "moderada", Decimal("35"), Decimal("2100")),
        )
        self.orden.refresh_from_db()
        self.assertEqual(
            (self.orden.estado, self.orden.descuento_novedad, self.orden.valor_total),
            (Orden.Estado.ENTREGADA, Decimal("2100"), Decimal("9900")),
        )
        decision = self.eventos(Evento.DECISION_NOVEDAD).get()
        self.assertEqual(decision.usuario, self.recepcionista)
        self.assertIn("1 x Camisa · Algodon: moderada 35 % → $2100.00", decision.detalle)
        self.assertIn("Nuevo total $9900.00", decision.detalle)
        self.assertIn("Con novedad → Entregada", self.eventos(Evento.ENTREGA).get().detalle)
        self.assertIn("$2100.00 devueltos al cliente", self.eventos(Evento.DEVOLUCION).get().detalle)

    def test_si_el_porcentaje_da_menos_del_minimo_se_aplica_el_minimo(self):
        novedad = self.con_novedad_en_la_entrega()

        self.decidir(
            Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            gravedades=[{"novedad": novedad.pk, "gravedad": "leve"}],
        )

        # 15 % de 6000 son 900; el minimo por prenda es 2000.
        novedad.refresh_from_db()
        self.assertEqual(novedad.monto_descuento, Decimal("2000"))

    def test_lo_descontado_a_una_prenda_no_pasa_del_tope(self):
        primera = self.con_novedad_en_la_entrega()
        self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)
        self.de_nuevo_lista()
        self.entregar(self.novedad(self.camisa_1), self.coincide(self.camisa_2))
        segunda = Novedad.objects.filter(prenda=self.camisa_1).last()

        self.decidir(
            Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            gravedades=[{"novedad": segunda.pk, "gravedad": "notoria"}],
        )

        primera.refresh_from_db()
        segunda.refresh_from_db()
        # Tope: 50 % de 6000 = 3000; ya llevaba 2000 del reproceso.
        self.assertEqual((primera.monto_descuento, segunda.monto_descuento), (Decimal("2000"), Decimal("1000")))
        self.orden.refresh_from_db()
        self.assertEqual((self.orden.estado, self.orden.valor_total), (Orden.Estado.ENTREGADA, Decimal("9000")))

    def test_hay_que_indicar_la_gravedad_de_cada_prenda_con_novedad(self):
        novedad = self.con_novedad_en_la_entrega()

        for gravedades in ([], [{"novedad": 999, "gravedad": "leve"}]):
            with self.subTest(gravedades=gravedades):
                response = self.decidir(Novedad.Decision.ENTREGAR_CON_DESCUENTO, gravedades=gravedades)

                self.assertEqual(response.status_code, 400)
                self.assertIn("gravedad de cada prenda", str(response.json()))
        novedad.refresh_from_db()
        self.assertIsNone(novedad.decision)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)

    def test_entregar_con_descuento_exige_que_el_pago_cubra_el_nuevo_total(self):
        novedad = self.con_novedad_en_la_entrega(pago="5000")

        response = self.decidir(
            Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            gravedades=[{"novedad": novedad.pk, "gravedad": "leve"}],
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("saldo pendiente $5000.00", str(response.json()))
        novedad.refresh_from_db()
        self.assertEqual((novedad.decision, novedad.monto_descuento), (None, 0))
        self.orden.refresh_from_db()
        self.assertEqual((self.orden.estado, self.orden.valor_total), (Orden.Estado.CON_NOVEDAD, Decimal("12000")))

    def test_reprocesar_con_descuento_vuelve_al_mismo_operario_y_deja_saldo_a_favor(self):
        novedad = self.con_novedad_en_la_entrega()

        response = self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["saldo_a_favor"], "2000.00")
        novedad.refresh_from_db()
        self.assertEqual((novedad.porcentaje_descuento, novedad.monto_descuento), (Decimal("20"), Decimal("2000")))
        self.orden.refresh_from_db()
        self.assertEqual(
            (self.orden.estado, self.orden.operario, self.orden.numero_reprocesos, self.orden.valor_total),
            (Orden.Estado.EN_PROCESO, self.operario, 1, Decimal("10000")),
        )
        self.assertIn("Con novedad → En proceso", self.eventos(Evento.DECISION_NOVEDAD).get().detalle)
        self.assertFalse(self.eventos(Evento.REASIGNACION).exists())
        self.assertFalse(self.eventos(Evento.DEVOLUCION).exists())

        self.de_nuevo_lista()
        entrega = self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(entrega.status_code, 200, entrega.json())
        self.assertEqual(entrega.json()["saldo_a_favor"], "0.00")
        self.assertIn("$2000.00 devueltos al cliente", self.eventos(Evento.DEVOLUCION).get().detalle)

    def test_reprocesar_con_otro_operario_queda_como_reasignacion(self):
        self.con_novedad_en_la_entrega()

        response = self.decidir(
            Novedad.Decision.REPROCESAR_CON_DESCUENTO, operario=self.otro_operario.pk
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.operario, self.otro_operario)
        self.assertEqual(
            self.eventos(Evento.REASIGNACION).get().detalle,
            "op → op2 (reproceso por novedad de la entrega)",
        )

    def test_si_el_operario_no_esta_activo_hay_que_elegir_otro(self):
        self.con_novedad_en_la_entrega()
        User.objects.filter(pk=self.operario.pk).update(is_active=False)

        sin_elegir = self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)
        al_inactivo = self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO, operario=self.operario.pk)

        self.assertEqual(sin_elegir.status_code, 400)
        self.assertIn("selecciona otro", str(sin_elegir.json()))
        self.assertEqual(al_inactivo.status_code, 400)
        response = self.decidir(
            Novedad.Decision.REPROCESAR_CON_DESCUENTO, operario=self.otro_operario.pk
        )
        self.assertEqual(response.status_code, 200, response.json())

    def test_la_novedad_de_la_entrega_no_admite_continuar_ni_no_continuar(self):
        self.con_novedad_en_la_entrega()

        for decision in (
            Novedad.Decision.CONTINUAR,
            Novedad.Decision.NO_CONTINUAR,
            Novedad.Decision.REPROCESAR,
        ):
            with self.subTest(decision=decision):
                response = self.decidir(decision)

                self.assertEqual(response.status_code, 400)
                self.assertIn('"Entregar con descuento", "Reprocesar con descuento"', str(response.json()))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.CON_NOVEDAD)

    def test_la_novedad_del_proceso_no_admite_las_decisiones_con_descuento(self):
        self.registrar_novedad()

        for decision in (
            Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            Novedad.Decision.REPROCESAR_CON_DESCUENTO,
        ):
            with self.subTest(decision=decision):
                self.assertEqual(self.decidir(decision).status_code, 400)

    def test_cambiar_la_configuracion_no_altera_lo_ya_descontado(self):
        novedad = self.con_novedad_en_la_entrega()
        self.decidir(Novedad.Decision.REPROCESAR_CON_DESCUENTO)

        ConfiguracionDescuentoNovedad.objects.filter(pk=1).update(
            porcentaje_reproceso=Decimal("40"), monto_minimo=Decimal("0")
        )
        self.de_nuevo_lista()
        self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))

        novedad.refresh_from_db()
        self.assertEqual((novedad.porcentaje_descuento, novedad.monto_descuento), (Decimal("20"), Decimal("2000")))


class ConfiguracionDescuentosNovedadTests(APITestCase):
    url = "/api/ordenes/descuentos-novedad"

    def setUp(self):
        self.admin = User.objects.create_user(username="jefe", password="x", rol=User.Rol.ADMINISTRADOR)
        self.recepcionista = User.objects.create_user(
            username="recepcion", password="x", rol=User.Rol.RECEPCIONISTA
        )

    def test_arranca_con_los_valores_acordados(self):
        self.client.force_authenticate(self.recepcionista)

        datos = self.client.get(self.url).json()

        self.assertEqual(
            {k: v for k, v in datos.items() if k != "actualizado_en"},
            {
                "porcentaje_leve": "15.00",
                "porcentaje_moderada": "35.00",
                "porcentaje_notoria": "50.00",
                "porcentaje_reproceso": "20.00",
                "monto_minimo": "2000.00",
                "tope_porcentaje": "50.00",
            },
        )

    def test_el_administrador_la_cambia_y_queda_registrado(self):
        self.client.force_authenticate(self.admin)

        response = self.client.patch(
            self.url, {"porcentaje_leve": "10", "monto_minimo": "3000"}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(ConfiguracionDescuentoNovedad.actual().porcentaje_leve, Decimal("10"))
        cambio = CambioConfiguracionDescuento.objects.get()
        self.assertEqual(cambio.usuario, self.admin)
        self.assertEqual(cambio.detalle, "Leve: 15 % → 10 %; Monto minimo: 2000 → 3000")
        cambios = self.client.get(f"{self.url}/cambios").json()
        self.assertEqual([c["detalle"] for c in cambios], [cambio.detalle])

    def test_sin_cambios_reales_no_registra_nada(self):
        self.client.force_authenticate(self.admin)

        self.client.patch(self.url, {"porcentaje_leve": "15"}, format="json")

        self.assertFalse(CambioConfiguracionDescuento.objects.exists())

    def test_solo_el_administrador_la_cambia(self):
        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        for usuario in (self.recepcionista, operario):
            with self.subTest(usuario=usuario.username):
                self.client.force_authenticate(usuario)

                self.assertEqual(
                    self.client.patch(self.url, {"porcentaje_leve": "1"}, format="json").status_code, 403
                )
                self.assertEqual(self.client.get(f"{self.url}/cambios").status_code, 403)
        self.assertEqual(ConfiguracionDescuentoNovedad.actual().porcentaje_leve, Decimal("15"))

    def test_rechaza_porcentajes_fuera_de_rango_o_desordenados(self):
        self.client.force_authenticate(self.admin)

        for datos in ({"porcentaje_leve": "-1"}, {"tope_porcentaje": "101"}, {"porcentaje_moderada": "60"}):
            with self.subTest(datos=datos):
                self.assertEqual(self.client.patch(self.url, datos, format="json").status_code, 400)
        self.assertFalse(CambioConfiguracionDescuento.objects.exists())


class DanosApiTests(EntregaEnMostradorMixin, APITestCase):
    url_danos = "/api/danos"

    def setUp(self):
        super().setUp()
        self.lista_para_entregar()
        self.entregar(self.dano(self.camisa_1), self.coincide(self.camisa_2))
        self.dano_registrado = DanoPrenda.objects.get()

    def pagar_dano(self, usuario, observacion="Transferencia a Ana"):
        self.client.force_authenticate(usuario)
        return self.client.post(
            f"{self.url_danos}/{self.dano_registrado.pk}/pago", {"observacion": observacion}, format="json"
        )

    def test_el_administrador_y_la_recepcionista_ven_los_casos(self):
        for usuario in (self.admin, self.recepcionista):
            with self.subTest(usuario=usuario.username):
                self.client.force_authenticate(usuario)

                casos = self.client.get(self.url_danos).json()

                self.assertEqual(len(casos), 1)
                caso = casos[0]
                self.assertEqual(
                    (caso["orden_codigo"], caso["cliente_nombre"], caso["tipo_nombre"], caso["estado_nombre"]),
                    (self.orden.codigo, "Ana Gomez", "Daño", "Pendiente de pago"),
                )
                self.assertEqual(
                    (
                        caso["valor_unitario_declarado"],
                        caso["valor_declarado"],
                        caso["valor_servicio"],
                        caso["operario_nombre"],
                    ),
                    ("120000.00", "120000.00", "6000.00", "op"),
                )
                self.assertEqual(caso["registrado_por_nombre"], "recepcion")
                self.assertEqual((caso["cantidad_afectada"], caso["prenda_cantidad"]), (1, 1))
                self.assertEqual(self.client.get(caso["foto_url"]).status_code, 200)

    def test_el_operario_no_ve_la_seccion(self):
        self.client.force_authenticate(self.operario)

        self.assertEqual(self.client.get(self.url_danos).status_code, 403)
        self.assertEqual(self.client.get(f"{self.url_danos}/{self.dano_registrado.pk}/foto").status_code, 403)

    def test_el_administrador_marca_el_pago_y_queda_en_el_historial(self):
        response = self.pagar_dano(self.admin)

        self.assertEqual(response.status_code, 200, response.json())
        self.dano_registrado.refresh_from_db()
        self.assertEqual(
            (self.dano_registrado.estado, self.dano_registrado.pagado_por, self.dano_registrado.observacion_pago),
            ("pagado", self.admin, "Transferencia a Ana"),
        )
        self.assertIsNotNone(self.dano_registrado.pagado_en)
        self.assertEqual(
            self.eventos(Evento.PAGO_DANO).get().detalle,
            "$120000.00 pagados al cliente por daño de 1 de 1 x Camisa · Algodon. Transferencia a Ana",
        )
        self.assertEqual(self.pagar_dano(self.admin).status_code, 400)

    def test_el_pago_exige_observacion(self):
        self.assertEqual(self.pagar_dano(self.admin, observacion=" ").status_code, 400)
        self.dano_registrado.refresh_from_db()
        self.assertEqual(self.dano_registrado.estado, "pendiente")

    def test_la_recepcionista_no_marca_el_pago(self):
        self.assertEqual(self.pagar_dano(self.recepcionista).status_code, 403)
        self.dano_registrado.refresh_from_db()
        self.assertEqual(self.dano_registrado.estado, "pendiente")

    def test_se_filtra_por_estado(self):
        self.pagar_dano(self.admin)
        self.client.force_authenticate(self.recepcionista)

        self.assertEqual(self.client.get(f"{self.url_danos}?estado=pendiente").json(), [])
        self.assertEqual(len(self.client.get(f"{self.url_danos}?estado=pagado").json()), 1)


class EntregaConMuchasFotosTests(CatalogoDePruebaMixin, APITestCase):
    def test_cinco_prendas_con_novedad_y_foto_de_500_kb_caben_en_una_entrega(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        self.registrar(*(self.prenda(self.planchado) for _ in range(5)))
        orden = Orden.objects.get()
        self.client.post(f"/api/ordenes/{orden.pk}/pagos", {"monto": "30000", "metodo": "efectivo"}, format="json")
        Orden.objects.filter(pk=orden.pk).update(estado=Orden.Estado.LISTA)
        foto = data_url(JPEG[:4] + b"0" * (500 * 1024 - 4))

        response = self.client.post(
            f"/api/ordenes/{orden.pk}/entrega",
            {
                "prendas": [
                    {"prenda": p.pk, "resultado": "novedad", "observacion": "Mancha", "foto": foto}
                    for p in orden.prendas.all()
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertEqual(Novedad.objects.count(), 5)


class AcumularPuntosTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # Dos prendas: 6000 + 10000 = 16000.
        self.registrar(self.prenda(self.planchado), self.prenda(self.lavado, color="rojo"))
        self.orden = Orden.objects.get()

    def pagar(self, monto="16000"):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos",
            {"monto": monto, "metodo": "efectivo"},
            format="json",
        )

    def entregar(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)
        verificaciones = [{"prenda": p.pk, "coincide": True} for p in self.orden.prendas.all()]
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/entrega", {"prendas": verificaciones}, format="json"
        )

    def puntos(self):
        self.cliente.refresh_from_db()
        return self.cliente.puntos

    def test_al_cerrar_la_orden_pagada_suma_los_puntos_al_saldo_del_cliente(self):
        self.pagar()

        response = self.entregar()

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.puntos(), 16)
        evento = self.orden.historial.filter(tipo_evento=Evento.ENTREGA).get()
        self.assertIn("Puntos: +16 (saldo 16)", evento.detalle)

    def test_los_puntos_se_suman_al_saldo_anterior(self):
        Cliente.objects.filter(pk=self.cliente.pk).update(puntos=5)
        self.pagar()

        self.entregar()

        self.assertEqual(self.puntos(), 21)

    def test_pagar_sin_cerrar_la_orden_no_suma_puntos(self):
        self.pagar()

        self.assertEqual(self.puntos(), 0)

    def test_si_la_base_falla_no_se_suman_puntos_ni_se_cierra_la_orden(self):
        self.pagar()

        with mock.patch.object(
            Cliente, "save", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR") as logs:
            response = self.entregar()

        self.assertEqual(response.status_code, 503)
        self.assertIn("sin conexion", "\n".join(logs.output))
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)
        self.assertEqual(self.puntos(), 0)
        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.ENTREGA).exists())


def otras_apps(executor):
    # notificaciones depende de la ultima migracion de ordenes: su estado arrastraria
    # el modelo actual de Orden sobre una tabla ya revertida.
    return [
        nodo
        for nodo in executor.loader.graph.leaf_nodes()
        if nodo[0] not in ("ordenes", "notificaciones")
    ]


class MigracionValorUnitarioDeclaradoTests(TransactionTestCase):
    antes = [("ordenes", "0013_dano_cantidad_afectada")]
    despues = [("ordenes", "0014_dano_valor_unitario_declarado")]

    def test_un_dano_existente_conserva_su_total_y_reparte_el_valor_por_unidad(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.antes)
        # Todo con los modelos de ese momento: la tabla de ordenes tambien era distinta.
        otras = otras_apps(executor)
        apps = executor.loader.project_state(otras + self.antes).apps
        recepcion = apps.get_model("accounts", "User").objects.create(username="r", rol="recepcionista")
        cliente = apps.get_model("clientes", "Cliente").objects.create(
            documento="1", nombre_completo="Pilar", telefono="3"
        )
        orden = apps.get_model("ordenes", "Orden").objects.create(
            codigo="SW-VIEJA001", cliente=cliente, recepcionista=recepcion
        )
        prenda = apps.get_model("ordenes", "Prenda").objects.create(
            orden=orden,
            tipo_prenda=apps.get_model("catalogo", "TipoPrenda").objects.create(nombre="Pantalon"),
            cantidad=3,
        )
        apps.get_model("ordenes", "DanoPrenda").objects.create(
            orden_id=orden.pk,
            prenda_id=prenda.pk,
            tipo="perdida",
            cantidad_afectada=3,
            descripcion="No aparece",
            valor_declarado=Decimal("75000"),
            valor_servicio=Decimal("54000"),
        )

        executor.loader.build_graph()
        executor.migrate(self.despues)

        dano = DanoPrenda.objects.get()
        self.assertEqual(
            (dano.valor_declarado, dano.valor_unitario_declarado, dano.valor_servicio),
            (Decimal("75000"), Decimal("25000"), Decimal("54000")),
        )

    def tearDown(self):
        # La base vuelve a la ultima migracion para las pruebas que siguen.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())



class MigracionTipoDeQuejaTests(TransactionTestCase):
    antes = [("ordenes", "0017_queja")]
    despues = [("ordenes", "0018_queja_tipo_y_orden_opcional")]

    def test_las_quejas_anteriores_quedan_como_queja(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.antes)
        otras = otras_apps(executor)
        apps = executor.loader.project_state(otras + self.antes).apps
        recepcion = apps.get_model("accounts", "User").objects.create(username="r", rol="recepcionista")
        cliente = apps.get_model("clientes", "Cliente").objects.create(
            documento="1", nombre_completo="Pilar", telefono="3"
        )
        orden = apps.get_model("ordenes", "Orden").objects.create(
            codigo="SW-VIEJA001", cliente=cliente, recepcionista=recepcion
        )
        apps.get_model("ordenes", "Queja").objects.create(
            orden=orden, nombre="Pilar", documento="1", correo="p@x.co", mensaje="Mancha"
        )

        executor.loader.build_graph()
        executor.migrate(self.despues)
        apps = executor.loader.project_state(otras + self.despues).apps

        queja = apps.get_model("ordenes", "Queja").objects.get()
        self.assertEqual((queja.tipo, queja.orden.codigo), (Queja.Tipo.QUEJA, "SW-VIEJA001"))

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

BOGOTA = ZoneInfo("America/Bogota")


def en_bogota(dia, hora, mes=11):
    return datetime(2026, mes, dia, hora, tzinfo=BOGOTA)


class Relacion(list):
    """Imita lo que la estimacion lee de un related manager."""

    def all(self):
        return self

    def order_by(self, *campos):
        return self

    def last(self):
        return self[-1] if self else None


def orden_simulada(estado, prendas=3, cambios=(), novedad_desde=None, cache=None):
    """`cambios`: (momento, detalle) de los eventos de cambio de estado, en orden."""
    return SimpleNamespace(
        estado=estado,
        fecha_estimada_entrega=cache,
        creado_en=cambios[0][0] if cambios else en_bogota(1, 8),
        prendas=Relacion([SimpleNamespace(cantidad=prendas, dano=None)]),
        historial=Relacion(
            SimpleNamespace(fecha=momento, tipo_evento=Evento.CAMBIO_ESTADO, detalle=detalle)
            for momento, detalle in cambios
        ),
        novedades=Relacion([SimpleNamespace(estado_anterior=novedad_desde)] if novedad_desde else []),
    )


class EstimacionFechaEntregaTests(SimpleTestCase):
    """Noviembre de 2026: el lunes 16 es festivo (Independencia de Cartagena)."""

    def estimar(self, estado, desde, ahora=None, prendas=3, **extra):
        cambios = extra.pop("cambios", [(desde, f"Anterior → {estado}")])
        orden = orden_simulada(estado, prendas, cambios, **extra)
        return calcular_fecha_estimada(orden, ahora or desde)

    def test_horas_en_proceso_por_rango_de_prendas(self):
        esperado = {
            1: 24, 4: 24, 5: 48, 7: 48, 8: 72, 10: 72, 11: 96, 15: 96, 16: 120, 20: 120,
            21: 144, 30: 144, 31: 168, 40: 168, 41: 192, 55: 216,
        }
        self.assertEqual({n: horas_en_proceso(n) for n in esperado}, esperado)

    def test_48_horas_son_2_dias_y_60_horas_son_3(self):
        # Clasificada con 3 prendas: 12 + 24 + 12 = 48 h. En proceso con 5: 48 + 12 = 60 h.
        self.assertEqual(self.estimar("Clasificada", en_bogota(23, 8)), date(2026, 11, 25))
        self.assertEqual(self.estimar("En proceso", en_bogota(23, 8), prendas=5), date(2026, 11, 26))

    def test_una_orden_de_31_prendas_suma_un_dia_mas_en_proceso(self):
        # 12 + 168 + 12 = 192 h = 8 dias habiles desde el lunes 23 (sin el domingo 29).
        self.assertEqual(self.estimar("Clasificada", en_bogota(23, 8), prendas=31), date(2026, 12, 2))

    def test_al_avanzar_de_etapa_se_recalcula_con_lo_que_falta(self):
        recibida = self.estimar("Recibida", en_bogota(23, 8))
        en_proceso = self.estimar(
            "En proceso", en_bogota(24, 9),
            cambios=[(en_bogota(23, 8), "En espera → Recibida"), (en_bogota(24, 9), "Clasificada → En proceso")],
        )

        self.assertEqual(recibida, date(2026, 11, 25))
        self.assertEqual(en_proceso, date(2026, 11, 26))

    def test_la_etapa_atrasada_se_recalcula_desde_ahora_con_margen_y_nunca_queda_en_el_pasado(self):
        # En proceso desde el lunes 23 (24 h): el jueves 26 ya va atrasada: 12 h de margen + 12 h.
        atrasada = self.estimar("En proceso", en_bogota(23, 8), ahora=en_bogota(26, 10))
        mucho_despues = self.estimar("En proceso", en_bogota(2, 8), ahora=en_bogota(26, 10))

        self.assertEqual(atrasada, date(2026, 11, 27))
        self.assertEqual(mucho_despues, date(2026, 11, 27))

    def test_el_reproceso_por_una_novedad_cuenta_en_proceso_de_nuevo(self):
        fecha = self.estimar(
            "En proceso", None, ahora=en_bogota(25, 10),
            cambios=[
                (en_bogota(23, 8), "Clasificada → En proceso"),
                (en_bogota(23, 14), "En proceso → Con novedad"),
                (en_bogota(25, 9), "Agregar servicio: Ana pide lavarla. Con novedad → En proceso"),
            ],
        )

        self.assertEqual(fecha, date(2026, 11, 27))

    def test_con_novedad_se_estima_desde_la_etapa_en_que_estaba(self):
        fecha = self.estimar(
            "Con novedad", None, ahora=en_bogota(24, 10), novedad_desde="Control de calidad",
            cambios=[(en_bogota(24, 8), "En proceso → Control de calidad"),
                     (en_bogota(24, 9), "Control de calidad → Con novedad")],
        )

        self.assertEqual(fecha, date(2026, 11, 25))

    def test_lista_y_entregada_conservan_la_ultima_estimacion_y_las_demas_no_tienen(self):
        for estado, esperado in (
            ("Lista para entrega", date(2026, 11, 20)),
            ("Entregada", date(2026, 11, 20)),
            ("Cancelada", None),
            ("En espera", None),
        ):
            with self.subTest(estado=estado):
                orden = orden_simulada(estado, cache=date(2026, 11, 20))
                self.assertEqual(calcular_fecha_estimada(orden, en_bogota(30, 8)), esperado)

    def test_recibida_un_sabado_se_entrega_el_martes_o_el_miercoles_si_el_lunes_es_festivo(self):
        self.assertEqual(self.estimar("Recibida", en_bogota(21, 8)), date(2026, 11, 24))
        self.assertEqual(self.estimar("Recibida", en_bogota(14, 8)), date(2026, 11, 18))

    def test_dias_habiles_de_lunes_a_sabado_sin_domingos_ni_festivos(self):
        casos = [
            ("sabado mas 1 es lunes", date(2026, 11, 21), 1, date(2026, 11, 23)),
            ("sabado con lunes festivo", date(2026, 11, 14), 1, date(2026, 11, 17)),
            ("domingo es el siguiente habil", date(2026, 11, 22), 0, date(2026, 11, 23)),
            ("domingo antes de festivo", date(2026, 11, 15), 0, date(2026, 11, 17)),
            ("puente festivo en medio", date(2026, 11, 13), 2, date(2026, 11, 17)),
            ("un dia habil con 0 es el mismo", date(2026, 11, 20), 0, date(2026, 11, 20)),
            ("Semana Santa", date(2026, 4, 1), 1, date(2026, 4, 4)),
        ]
        for nombre, desde, dias, esperado in casos:
            with self.subTest(nombre):
                self.assertEqual(sumar_dias_habiles(desde, dias), esperado)

    def test_un_recalculo_el_viernes_puede_caer_en_sabado(self):
        fecha = self.estimar("En proceso", en_bogota(18, 8), ahora=en_bogota(20, 10))

        self.assertEqual(fecha, date(2026, 11, 21))

    def test_un_recalculo_que_caeria_en_domingo_pasa_al_lunes(self):
        fecha = self.estimar("En proceso", en_bogota(18, 8), ahora=en_bogota(21, 10))

        self.assertEqual(fecha, date(2026, 11, 23))


class FechaEstimadaEnLaApiTests(CatalogoDePruebaMixin, APITestCase):
    def test_ningun_endpoint_muestra_horas_duraciones_ni_margenes(self):
        self.crear_catalogo()
        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_authenticate(self.recepcionista)
        orden = self.registrar(self.prenda(self.planchado)).json()
        url = f"/api/ordenes/{orden['id']}"
        self.client.post(f"{url}/pagos", {"monto": "6000", "metodo": "efectivo"}, format="json")
        self.client.post(f"{url}/asignacion", {"operario": operario.pk}, format="json")

        respuestas = [self.client.get(url).json(), self.client.get("/api/ordenes").json()]
        self.client.force_authenticate(operario)
        respuestas.append(self.client.get("/api/ordenes/bandeja").json())
        self.client.force_authenticate(None)
        respuestas.append(self.client.get(f"/api/ordenes/consulta/{orden['codigo']}").json())

        hoy = timezone.localdate()
        self.assertEqual(respuestas[0]["fecha_estimada_entrega"], sumar_dias_habiles(hoy, 2).isoformat())
        for respuesta in respuestas:
            texto = str(respuesta).lower()
            for interno in ("duracion", "horas", "margen"):
                self.assertNotIn(interno, texto)


class ComprobanteAlAbonarTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # Una camisa de algodon de 2,5 kg con lavado (4000/kg = 10000) y planchado (6000).
        self.orden = Orden.objects.get(
            pk=self.registrar(self.prenda(self.lavado, self.planchado)).json()["id"]
        )

    def pagar(self, monto, metodo="efectivo"):
        return self.client.post(
            f"/api/ordenes/{self.orden.pk}/pagos", {"monto": monto, "metodo": metodo}, format="json"
        )

    def test_al_alcanzar_el_abono_minimo_se_genera_el_comprobante_de_abono(self):
        self.pagar("5000")

        comprobante = Comprobante.objects.get()
        self.orden.refresh_from_db()
        self.assertEqual((comprobante.orden, comprobante.tipo), (self.orden, Comprobante.Tipo.ABONO))
        contenido = comprobante.contenido
        self.assertEqual(
            {k: v for k, v in contenido.items() if k not in ("prendas", "pagos")},
            {
                "codigo": self.orden.codigo,
                "cliente": "Ana Gomez",
                "subtotal": "16000.00",
                "descuento": "0.00",
                "total_servicio": "16000.00",
                "total_pagado": "5000.00",
                "saldo_pendiente": "11000.00",
                "fecha_estimada_entrega": self.orden.fecha_estimada_entrega.isoformat(),
            },
        )
        self.assertEqual(
            contenido["prendas"],
            [
                {
                    "tipo_prenda": "Camisa",
                    "material": "Algodon",
                    "cantidad": 1,
                    "servicios": [
                        {"servicio": "Lavado", "valor": "10000.00"},
                        {"servicio": "Planchado", "valor": "6000.00"},
                    ],
                    "valor": "16000.00",
                }
            ],
        )
        self.assertEqual(len(contenido["pagos"]), 1)
        self.assertEqual(
            (contenido["pagos"][0]["metodo"], contenido["pagos"][0]["monto"]), ("Efectivo", "5000.00")
        )
        self.assertRegex(contenido["pagos"][0]["fecha"], r"-05:00$")

    def test_el_descuento_del_comprobante_incluye_los_puntos_canjeados(self):
        Cliente.objects.filter(pk=self.cliente.pk).update(puntos=500)
        canje = self.client.post(
            f"/api/ordenes/{self.orden.pk}/canje-puntos", {"puntos": 300}, format="json"
        )
        self.assertEqual(canje.status_code, 200, canje.json())

        self.pagar("5000")

        contenido = Comprobante.objects.get().contenido
        self.assertEqual(contenido["subtotal"], "16000.00")
        self.assertEqual(contenido["descuento"], "3000.00")
        self.assertEqual(contenido["total_servicio"], "13000.00")
        self.assertEqual(contenido["saldo_pendiente"], "8000.00")

    def test_un_pago_por_debajo_del_abono_no_genera_comprobante(self):
        self.pagar("1000")

        self.assertFalse(Comprobante.objects.exists())

    def test_el_comprobante_queda_congelado_aunque_despues_haya_mas_pagos_o_cambien_las_tarifas(self):
        self.pagar("5000")
        antes = Comprobante.objects.get().contenido

        self.pagar("3000", "tarjeta")
        Tarifa.objects.filter(servicio=self.planchado).update(valor_base=Decimal("9000"))

        self.assertEqual(Comprobante.objects.count(), 1)
        self.assertEqual(Comprobante.objects.get().contenido, antes)

    def test_si_falla_el_comprobante_no_se_registra_el_pago_ni_cambia_el_estado(self):
        with mock.patch(
            "ordenes.comprobantes.Comprobante.save", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR"):
            response = self.pagar("5000")

        self.assertEqual(response.status_code, 503)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.EN_ESPERA)
        self.assertEqual(self.orden.total_pagado(), 0)
        self.assertFalse(Comprobante.objects.exists())

    def test_una_orden_cancelada_no_genera_comprobante(self):
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/cancelacion", {"motivo": "Se retracto"}, format="json"
        )

        self.assertFalse(Comprobante.objects.exists())


class ComprobanteAlEntregarTests(EntregaEnMostradorMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.lista_para_entregar()

    def comprobantes(self, usuario=None):
        self.client.force_authenticate(usuario or self.recepcionista)
        return self.client.get(f"/api/ordenes/{self.orden.pk}/comprobantes")

    def test_al_entregar_se_genera_el_comprobante_con_los_pagos_y_el_estado(self):
        self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))

        comprobante = Comprobante.objects.get(tipo=Comprobante.Tipo.ENTREGA)
        contenido = comprobante.contenido
        self.assertEqual(
            (contenido["estado"], contenido["estado_pago"], contenido["total_servicio"], contenido["total_pagado"]),
            ("Entregada", "Pagada", "12000.00", "12000.00"),
        )
        self.assertTrue(contenido["fecha_entrega"])
        self.assertEqual([p["monto"] for p in contenido["pagos"]], ["12000.00"])
        self.assertEqual([p["observaciones"] for p in contenido["prendas"]], [[], []])
        self.assertEqual(contenido["prendas"][0]["servicios"], [{"servicio": "Planchado", "valor": "6000.00"}])

    def test_el_comprobante_de_entrega_lista_las_observaciones_de_cada_prenda(self):
        self.client.force_authenticate(self.recepcionista)
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.EN_PROCESO)
        self.client.force_authenticate(self.operario)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/novedades",
            {"prenda": self.camisa_2.pk, "descripcion": "Mancha de tinta", "foto": data_url(JPEG)},
            format="json",
        )
        self.client.force_authenticate(self.recepcionista)
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/decision",
            {"decision": "continuar", "observacion": "Ana autoriza"},
            format="json",
        )
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.LISTA)

        response = self.entregar(self.perdida(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 200, response.json())
        prendas = Comprobante.objects.get(tipo=Comprobante.Tipo.ENTREGA).contenido["prendas"]
        self.assertEqual(
            [p["observaciones"] for p in prendas],
            [["Pérdida: No aparece en la bodega"], ["Mancha de tinta"]],
        )

    def test_entregar_con_descuento_tambien_genera_el_comprobante(self):
        self.entregar(self.novedad(self.camisa_1), self.coincide(self.camisa_2))
        self.client.force_authenticate(self.recepcionista)
        novedad = Novedad.objects.get()
        self.client.post(
            f"/api/ordenes/{self.orden.pk}/decision",
            {
                "decision": "entregar_con_descuento",
                "observacion": "Ana acepta",
                "gravedades": [{"novedad": novedad.pk, "gravedad": "leve"}],
            },
            format="json",
        )

        contenido = Comprobante.objects.get(tipo=Comprobante.Tipo.ENTREGA).contenido
        self.assertEqual(contenido["estado"], "Entregada")
        self.assertEqual(contenido["prendas"][0]["observaciones"], ["Costura desviada en el puno"])

    def test_la_recepcionista_y_el_administrador_pueden_volver_a_ver_los_comprobantes(self):
        self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))

        for usuario in (self.recepcionista, self.admin):
            with self.subTest(usuario=usuario.username):
                response = self.comprobantes(usuario)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [(c["tipo"], c["tipo_nombre"]) for c in response.json()],
                    [("entrega", "Comprobante de entrega")],
                )
                self.assertEqual(response.json()[0]["contenido"]["codigo"], self.orden.codigo)

    def test_el_operario_y_quien_no_tiene_sesion_no_ven_los_comprobantes(self):
        self.assertEqual(self.comprobantes(self.operario).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"/api/ordenes/{self.orden.pk}/comprobantes").status_code, 403)

    def test_si_falla_el_comprobante_la_orden_no_se_entrega(self):
        with mock.patch(
            "ordenes.comprobantes.Comprobante.save", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR"):
            response = self.entregar(self.coincide(self.camisa_1), self.coincide(self.camisa_2))

        self.assertEqual(response.status_code, 503)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.LISTA)
        self.assertFalse(Comprobante.objects.exists())
        self.assertFalse(self.eventos(Evento.ENTREGA).exists())


class ComprobanteInmutableTests(TestCase):
    def setUp(self):
        self.orden = crear_orden()
        self.comprobante = Comprobante.objects.create(
            orden=self.orden, tipo=Comprobante.Tipo.ABONO, contenido={"codigo": self.orden.codigo}
        )

    def test_no_se_puede_editar_ni_borrar(self):
        self.comprobante.contenido = {"codigo": "otro"}
        with self.assertRaises(PermissionDenied):
            self.comprobante.save()
        with self.assertRaises(PermissionDenied):
            self.comprobante.delete()
        with self.assertRaises(PermissionDenied):
            Comprobante.objects.update(contenido={})
        with self.assertRaises(PermissionDenied):
            Comprobante.objects.all().delete()

    def test_solo_hay_un_comprobante_de_cada_tipo_por_orden(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Comprobante.objects.create(orden=self.orden, tipo=Comprobante.Tipo.ABONO, contenido={})


class RegistrarQuejaApiTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.orden = crear_orden(codigo="SW-ABCD2345")
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.ENTREGADA)

    def enviar(self, **cambios):
        datos = {
            "tipo": "queja",
            "codigo_orden": "SW-ABCD2345",
            "nombre": "Ana Gomez",
            "documento": "1090123456",
            "correo": "ana@example.com",
            "telefono": "3001112233",
            "mensaje": "La camisa llego con una mancha.",
        }
        datos.update(cambios)
        return self.client.post("/api/pqrs", datos, format="json")

    def test_sin_sesion_registra_la_queja_de_una_orden_entregada_pendiente_de_gestion(self):
        response = self.enviar()

        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(response.json()["estado"], "Pendiente")
        queja = Queja.objects.get()
        self.assertEqual(queja.orden, self.orden)
        self.assertEqual(queja.estado, Queja.Estado.PENDIENTE)
        self.assertEqual(queja.mensaje, "La camisa llego con una mancha.")

    def test_el_telefono_es_opcional(self):
        self.assertEqual(self.enviar(telefono="").status_code, 201)

    def test_rechaza_la_queja_de_una_orden_no_entregada(self):
        for estado in Orden.Estado.values:
            if estado == Orden.Estado.ENTREGADA:
                continue
            with self.subTest(estado=estado):
                Orden.objects.filter(pk=self.orden.pk).update(estado=estado)

                response = self.enviar()

                self.assertEqual(response.status_code, 400)
                self.assertIn("solo aplica a ordenes ya entregadas", str(response.json()))
        self.assertFalse(Queja.objects.exists())

    def test_rechaza_un_codigo_que_no_existe(self):
        response = self.enviar(codigo_orden="SW-ZZZZ9999")

        self.assertEqual(response.status_code, 400)
        self.assertIn("No encontramos una orden con ese codigo", str(response.json()))

    def test_queja_peticion_y_reclamo_exigen_el_codigo_de_la_orden(self):
        for tipo in ("queja", "peticion", "reclamo"):
            with self.subTest(tipo=tipo):
                response = self.enviar(tipo=tipo, codigo_orden="")

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"codigo_orden": ["Indica el codigo de la orden."]})
        self.assertEqual(self.enviar(tipo="reclamo", codigo_orden=None).status_code, 400)
        self.assertFalse(Queja.objects.exists())

    def test_la_sugerencia_no_necesita_codigo(self):
        response = self.enviar(tipo="sugerencia", codigo_orden="")

        self.assertEqual(response.status_code, 201, response.json())
        queja = Queja.objects.get()
        self.assertEqual((queja.tipo, queja.orden), (Queja.Tipo.SUGERENCIA, None))

    def test_la_sugerencia_con_codigo_exige_que_la_orden_exista(self):
        response = self.enviar(tipo="sugerencia", codigo_orden="SW-ZZZZ9999")

        self.assertEqual(response.status_code, 400)
        self.assertIn("No encontramos una orden con ese codigo", str(response.json()))
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.EN_PROCESO)
        self.assertEqual(self.enviar(tipo="sugerencia").status_code, 201)
        self.assertEqual(Queja.objects.get().orden, self.orden)

    def test_peticion_y_reclamo_aceptan_ordenes_no_entregadas(self):
        Orden.objects.filter(pk=self.orden.pk).update(estado=Orden.Estado.EN_PROCESO)

        for tipo in ("peticion", "reclamo"):
            with self.subTest(tipo=tipo):
                self.assertEqual(self.enviar(tipo=tipo).status_code, 201)
        self.assertEqual(
            sorted(Queja.objects.values_list("tipo", flat=True)), [Queja.Tipo.PETICION, Queja.Tipo.RECLAMO]
        )

    def test_guarda_el_tipo_de_solicitud(self):
        self.enviar(tipo="queja")

        self.assertEqual(Queja.objects.get().tipo, Queja.Tipo.QUEJA)

    def test_rechaza_un_tipo_desconocido(self):
        response = self.enviar(tipo="felicitacion")

        self.assertEqual(response.status_code, 400)
        self.assertIn("tipo", response.json())

    def test_limita_los_envios_por_ip(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {"pqrs": "2/hour"}):
            self.enviar()
            self.enviar(tipo="sugerencia")

            response = self.enviar()

        self.assertEqual(response.status_code, 429)
        self.assertEqual(Queja.objects.count(), 2)

    def test_rechaza_datos_incompletos_sin_registrar_nada(self):
        for campo in ("codigo_orden", "nombre", "documento", "correo", "mensaje"):
            with self.subTest(campo=campo):
                response = self.enviar(**{campo: ""})

                self.assertEqual(response.status_code, 400)
                self.assertIn(campo, response.json())
        self.assertEqual(self.enviar(correo="no-es-correo").status_code, 400)
        self.assertFalse(Queja.objects.exists())


class ConsultaPorDocumentoApiTests(CatalogoDePruebaMixin, APITestCase):
    URL = "/api/ordenes/consulta-por-documento"
    MENSAJE = "No encontramos pedidos con esos datos. Revisa tu cédula y el correo que registraste."

    def setUp(self):
        cache.clear()
        self.crear_catalogo()
        Cliente.objects.filter(pk=self.cliente.pk).update(correo="ana@example.com")
        self.tarifa_lavado = Tarifa.objects.get(tipo_prenda=self.camisa, servicio=self.lavado)
        self.tarifa_planchado = Tarifa.objects.get(tipo_prenda=self.camisa, servicio=self.planchado)
        self.numero = 0

    def orden(self, estado, total="10000", hace_dias=0):
        self.numero += 1
        orden = Orden.objects.create(
            codigo=f"SW-DOC{self.numero:05d}", cliente=self.cliente, recepcionista=self.recepcionista
        )
        Orden.objects.filter(pk=orden.pk).update(
            estado=estado,
            valor_total=Decimal(total),
            creado_en=timezone.now() - timedelta(days=hace_dias),
        )
        return orden

    def prenda(self, orden, cantidad=1, tipo=None, servicios=None):
        prenda = Prenda.objects.create(
            orden=orden, tipo_prenda=tipo or self.camisa, material=self.algodon, cantidad=cantidad, peso=Decimal("1")
        )
        for tarifa in servicios if servicios is not None else (self.tarifa_lavado,):
            OrdenServicio.objects.create(prenda=prenda, tarifa=tarifa, valor_aplicado=Decimal("1000"))
        return prenda

    def consultar(self, documento="1090123456", correo="ana@example.com"):
        return self.client.post(self.URL, {"documento": documento, "correo": correo}, format="json")

    def test_separa_activas_e_historial_de_mas_reciente_a_mas_antigua(self):
        estados = {
            Orden.Estado.EN_ESPERA: 7,
            Orden.Estado.CON_NOVEDAD: 6,
            Orden.Estado.EN_PROCESO: 1,
            Orden.Estado.LISTA: 3,
            Orden.Estado.ENTREGADA: 5,
            Orden.Estado.CANCELADA: 2,
        }
        codigos = {estado: self.orden(estado, hace_dias=dias).codigo for estado, dias in estados.items()}

        response = self.consultar()

        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertEqual(
            [o["codigo"] for o in datos["activas"]],
            [codigos[e] for e in (Orden.Estado.EN_PROCESO, Orden.Estado.LISTA, Orden.Estado.CON_NOVEDAD, Orden.Estado.EN_ESPERA)],
        )
        self.assertEqual(
            [o["codigo"] for o in datos["historial"]],
            [codigos[Orden.Estado.CANCELADA], codigos[Orden.Estado.ENTREGADA]],
        )

    def test_solo_expone_datos_no_confidenciales(self):
        self.prenda(self.orden(Orden.Estado.EN_PROCESO))

        datos = self.consultar().json()

        self.assertEqual(set(datos), {"activas", "historial"})
        orden = datos["activas"][0]
        self.assertEqual(set(orden), {"codigo", "estado", "total", "prendas", "calificacion"})
        self.assertEqual(set(orden["prendas"][0]), {"cantidad", "tipo_prenda", "servicios"})
        texto = str(datos)
        for privado in ("Ana Gomez", "1090123456", "ana@example.com", "3001112233", "recepcion"):
            self.assertNotIn(privado, texto)

    def test_agrupa_las_prendas_sin_las_danadas_o_perdidas_y_da_el_total_en_pesos(self):
        orden = self.orden(Orden.Estado.EN_PROCESO, total="16500.00")
        self.prenda(orden, cantidad=2, servicios=(self.tarifa_planchado, self.tarifa_lavado))
        self.prenda(orden, cantidad=1, servicios=(self.tarifa_lavado, self.tarifa_planchado))
        self.prenda(orden, tipo=self.pantalon)
        perdida = self.prenda(orden)
        DanoPrenda.objects.create(
            orden=orden,
            prenda=perdida,
            tipo=DanoPrenda.Tipo.PERDIDA,
            descripcion="No aparecio",
            valor_unitario_declarado=Decimal("1"),
            valor_declarado=Decimal("1"),
            valor_servicio=Decimal("1"),
        )

        datos = self.consultar().json()["activas"][0]

        self.assertEqual(datos["total"], 16500)
        self.assertEqual(
            datos["prendas"],
            [
                {"cantidad": 3, "tipo_prenda": "Camisa", "servicios": ["Lavado", "Planchado"]},
                {"cantidad": 1, "tipo_prenda": "Pantalon", "servicios": ["Lavado"]},
            ],
        )

    def test_cedula_inexistente_correo_equivocado_y_cliente_sin_correo_responden_igual(self):
        self.orden(Orden.Estado.EN_PROCESO)
        sin_correo = Cliente.objects.create(documento="555", nombre_completo="Luis", telefono="1")
        Orden.objects.create(codigo="SW-SINCORR1", cliente=sin_correo, recepcionista=self.recepcionista)

        for response in (
            self.consultar(documento="999999"),
            self.consultar(correo="otro@example.com"),
            self.consultar(documento="555", correo="luis@example.com"),
        ):
            with self.subTest(response=response):
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"detail": self.MENSAJE})

    def test_cedula_y_correo_son_obligatorios(self):
        for campo in ("documento", "correo"):
            with self.subTest(campo=campo):
                response = self.consultar(**{campo: "  "})

                self.assertEqual(response.status_code, 400)
                self.assertIn(campo, response.json())

    def test_el_correo_no_distingue_mayusculas_ni_espacios_y_la_cedula_ignora_espacios(self):
        self.orden(Orden.Estado.EN_PROCESO)

        response = self.consultar(documento=" 1090 123456 ", correo="  ANA@Example.COM ")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["activas"]), 1)

    def test_un_cliente_sin_ordenes_recibe_listas_vacias(self):
        self.assertEqual(self.consultar().json(), {"activas": [], "historial": []})

    def test_el_limite_por_documento_cuenta_tambien_los_intentos_fallidos(self):
        with mock.patch.dict(
            SimpleRateThrottle.THROTTLE_RATES, {"consulta-documento-cuenta": "3/hour"}
        ):
            for numero in range(3):
                self.assertEqual(self.consultar(correo=f"intento{numero}@x.co").status_code, 404)

            response = self.consultar()

        self.assertEqual(response.status_code, 429)

    def test_el_limite_por_ip_cuenta_todas_las_cedulas(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {"consulta-documento": "2/hour"}):
            self.consultar(documento="1")
            self.consultar(documento="2")

            response = self.consultar()

        self.assertEqual(response.status_code, 429)

    def test_funciona_con_la_sesion_de_un_operario_sin_turno(self):
        User.objects.create_user(username="pedro", password="clave-123", rol=User.Rol.OPERARIO)
        self.client.login(username="pedro", password="clave-123")
        self.orden(Orden.Estado.EN_PROCESO)

        self.assertEqual(self.consultar().status_code, 200)

    def test_exige_el_token_csrf_aunque_sea_publica(self):
        cliente = APIClient(enforce_csrf_checks=True)

        response = cliente.post(self.URL, {"documento": "1090123456", "correo": "ana@example.com"}, format="json")

        self.assertEqual(response.status_code, 403)

    def test_el_rastreo_por_codigo_no_cambia(self):
        orden = self.orden(Orden.Estado.EN_PROCESO)

        response = self.client.get(f"/api/ordenes/consulta/{orden.codigo}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["codigo"], orden.codigo)

    def test_las_consultas_no_crecen_con_el_numero_de_ordenes(self):
        self.prenda(self.orden(Orden.Estado.EN_PROCESO))
        with self.assertNumQueries(6):
            self.consultar()

        for estado in (Orden.Estado.ENTREGADA, Orden.Estado.CANCELADA, Orden.Estado.RECIBIDA):
            self.prenda(self.orden(estado))
            self.prenda(self.orden(estado), tipo=self.pantalon)
        cache.clear()
        with self.assertNumQueries(6):
            self.assertEqual(len(self.consultar().json()["historial"]), 4)


class ListaOrdenesPaginadaApiTests(APITestCase):
    URL = "/api/ordenes"

    def setUp(self):
        self.recepcionista = User.objects.create_user(username="rita", password="x", rol=User.Rol.RECEPCIONISTA)
        self.operario = User.objects.create_user(username="pedro", password="x", rol=User.Rol.OPERARIO)
        self.ana = Cliente.objects.create(documento="1090123456", nombre_completo="Ana Gomez", telefono="3001112233")
        self.luis = Cliente.objects.create(documento="88776655", nombre_completo="Luis Perez", telefono="3109998877")
        self.numero = 0
        self.client.force_authenticate(self.recepcionista)

    def orden(self, cliente=None, creada=None, estado=Orden.Estado.RECIBIDA, operario=None):
        self.numero += 1
        orden = Orden.objects.create(
            codigo=f"SW-LST{self.numero:05d}", cliente=cliente or self.ana, recepcionista=self.recepcionista
        )
        Orden.objects.filter(pk=orden.pk).update(
            creado_en=creada or timezone.now() - timedelta(minutes=100 - self.numero),
            estado=estado,
            operario=operario,
        )
        orden.refresh_from_db()
        return orden

    def listar(self, **params):
        return self.client.get(self.URL, params)

    def codigos(self, response):
        return [o["codigo"] for o in response.json()["resultados"]]

    def test_sin_parametros_devuelve_la_lista_completa_como_antes(self):
        ordenes = [self.orden() for _ in range(3)]

        response = self.listar()

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.json(), list)
        self.assertEqual([o["codigo"] for o in response.json()], [o.codigo for o in reversed(ordenes)])

    def test_pagina_con_el_tamano_pedido(self):
        ordenes = [self.orden() for _ in range(5)]

        datos = self.listar(tamano=2).json()

        self.assertEqual(
            {k: datos[k] for k in ("total", "pagina", "paginas", "tamano")},
            {"total": 5, "pagina": 1, "paginas": 3, "tamano": 2},
        )
        self.assertEqual(self.codigos(self.listar(tamano=2)), [ordenes[4].codigo, ordenes[3].codigo])
        self.assertEqual(self.codigos(self.listar(tamano=2, pagina=2)), [ordenes[2].codigo, ordenes[1].codigo])
        self.assertEqual(self.codigos(self.listar(tamano=2, pagina=3)), [ordenes[0].codigo])

    def test_por_defecto_trae_20_por_pagina(self):
        for _ in range(21):
            self.orden()

        datos = self.listar(pagina=1).json()

        self.assertEqual((datos["tamano"], datos["paginas"], len(datos["resultados"])), (20, 2, 20))

    def test_una_pagina_fuera_de_rango_viene_vacia(self):
        self.orden()

        response = self.listar(pagina=9)

        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["total"], response.json()["resultados"]), (1, []))

    def test_el_tamano_se_recorta_a_100(self):
        self.assertEqual(self.listar(tamano=500).json()["tamano"], 100)

    def test_parametros_invalidos_responden_400(self):
        for params in (
            {"pagina": "0"},
            {"pagina": "dos"},
            {"tamano": "-5"},
            {"estado": "Perdida"},
            {"anio": "veinte"},
            {"mes": "3"},
            {"anio": "2026", "dia": "4"},
            {"anio": "2026", "mes": "2", "dia": "31"},
            {"anio": "2026", "mes": "13"},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.listar(**params).status_code, 400)

    def test_busca_por_codigo_nombre_apellido_cedula_y_telefono(self):
        de_ana = self.orden()
        de_luis = self.orden(self.luis)

        for texto, esperada in (
            (de_ana.codigo.lower(), de_ana),
            ("ana", de_ana),
            ("PEREZ", de_luis),
            ("123456", de_ana),
            ("99988", de_luis),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(self.codigos(self.listar(buscar=texto)), [esperada.codigo])

    def test_varias_palabras_deben_coincidir_todas(self):
        self.orden()
        de_luis = self.orden(self.luis)

        self.assertEqual(self.codigos(self.listar(buscar="  luis   perez ")), [de_luis.codigo])
        self.assertEqual(self.codigos(self.listar(buscar="ana perez")), [])
        self.assertEqual(self.listar(buscar="   ").json()["total"], 2)

    def test_combina_la_busqueda_con_el_estado(self):
        self.orden()
        entregada = self.orden(estado=Orden.Estado.ENTREGADA)
        self.orden(self.luis, estado=Orden.Estado.ENTREGADA)

        self.assertEqual(self.codigos(self.listar(buscar="gomez", estado="Entregada")), [entregada.codigo])

    def test_filtra_por_fecha_de_creacion_en_hora_de_bogota(self):
        bogota = ZoneInfo("America/Bogota")
        noche = self.orden(creada=datetime(2026, 3, 14, 23, 30, tzinfo=bogota))
        siguiente = self.orden(creada=datetime(2026, 3, 15, 8, 0, tzinfo=bogota))
        abril = self.orden(creada=datetime(2026, 4, 2, 10, 0, tzinfo=bogota))
        anterior = self.orden(creada=datetime(2025, 12, 31, 23, 59, tzinfo=bogota))

        self.assertEqual(self.codigos(self.listar(anio=2026)), [abril.codigo, siguiente.codigo, noche.codigo])
        self.assertEqual(self.codigos(self.listar(anio=2026, mes=3)), [siguiente.codigo, noche.codigo])
        self.assertEqual(self.codigos(self.listar(anio=2026, mes=3, dia=14)), [noche.codigo])
        self.assertEqual(self.codigos(self.listar(anio=2025, mes=12, dia=31)), [anterior.codigo])

    def test_anios_lista_los_anos_con_ordenes_visibles(self):
        bogota = ZoneInfo("America/Bogota")
        self.orden(creada=datetime(2024, 6, 1, tzinfo=bogota))
        self.orden(creada=datetime(2026, 1, 1, 0, 30, tzinfo=bogota))
        self.orden(creada=datetime(2026, 5, 1, tzinfo=bogota))

        self.assertEqual(self.listar(estado="Cancelada").json()["anios"], [2026, 2024])

    def test_el_operario_solo_encuentra_sus_ordenes(self):
        suya = self.orden(operario=self.operario)
        self.orden()
        self.client.force_authenticate(self.operario)

        datos = self.listar(buscar="gomez").json()

        self.assertEqual((datos["total"], self.codigos(self.listar(buscar="gomez"))), (1, [suya.codigo]))

    def test_la_ultima_orden_creada_va_primero_al_paginar_y_al_buscar(self):
        primera = self.orden(creada=timezone.now() - timedelta(days=2))
        segunda = self.orden(creada=timezone.now() - timedelta(days=1))
        tercera = self.orden(creada=timezone.now())

        esperado = [tercera.codigo, segunda.codigo, primera.codigo]
        self.assertEqual(self.codigos(self.listar(pagina=1)), esperado)
        self.assertEqual(self.codigos(self.listar(buscar="ana")), esperado)

    def test_lo_pagado_coincide_con_la_lista_sin_paginar(self):
        orden = self.orden()
        Orden.objects.filter(pk=orden.pk).update(valor_total=Decimal("10000"))
        Pago.objects.create(orden=orden, monto=Decimal("3000"), metodo=Pago.Metodo.EFECTIVO)
        Pago.objects.create(orden=orden, monto=Decimal("2000"), metodo=Pago.Metodo.EFECTIVO)

        paginada = self.listar(pagina=1).json()["resultados"][0]
        completa = self.listar().json()[0]

        for campo in ("total_pagado", "saldo_pendiente", "pago_completo", "saldo_a_favor"):
            self.assertEqual(paginada[campo], completa[campo])
        self.assertEqual(paginada["total_pagado"], "5000.00")

    def con_prenda(self, orden):
        if not hasattr(self, "tarifa"):
            facil = NivelDificultad.objects.create(nombre="Facil", factor=Decimal("1"))
            self.material = Material.objects.create(nombre="Algodon", nivel_dificultad=facil)
            self.camisa = TipoPrenda.objects.create(nombre="Camisa")
            self.tarifa = Tarifa.objects.create(
                servicio=Servicio.objects.create(nombre="Lavado"),
                valor_base=Decimal("5000"),
                precio_por_kilo=Decimal("0"),
                plazo_entrega_dias=1,
                vigente_desde=date(2020, 1, 1),
            )
        prenda = Prenda.objects.create(orden=orden, tipo_prenda=self.camisa, material=self.material, peso=Decimal("1"))
        OrdenServicio.objects.create(prenda=prenda, tarifa=self.tarifa, valor_aplicado=Decimal("5000"))
        Pago.objects.create(orden=orden, monto=Decimal("1000"), metodo=Pago.Metodo.EFECTIVO)
        return orden

    def test_las_consultas_no_dependen_del_tamano_de_la_pagina(self):
        self.con_prenda(self.orden())
        with self.assertNumQueries(11):
            self.listar(pagina=1)

        for _ in range(6):
            self.con_prenda(self.orden())
        with self.assertNumQueries(11):
            self.assertEqual(len(self.listar(pagina=1).json()["resultados"]), 7)


class ListaDanosPaginadaApiTests(PruebasDeListaMixin, APITestCase):
    url = "/api/danos"
    con_fecha = True
    invalidos = ({"estado": "perdido", "pagina": "1"},)

    def setUp(self):
        self.client.force_authenticate(
            User.objects.create_user(username="rita", password="x", rol=User.Rol.RECEPCIONISTA)
        )
        self.camisa = TipoPrenda.objects.create(nombre="Camisa")
        self.numero = 0

    def crear(self, cuando, tipo=None, cliente=None, operario=None, estado=DanoPrenda.Estado.PENDIENTE):
        self.numero += 1
        orden = crear_orden(codigo=f"SW-DAN{self.numero:05d}")
        if cliente:
            Orden.objects.filter(pk=orden.pk).update(cliente=cliente)
        prenda = Prenda.objects.create(orden=orden, tipo_prenda=tipo or self.camisa)
        dano = DanoPrenda.objects.create(
            orden=orden,
            prenda=prenda,
            tipo=DanoPrenda.Tipo.DANO,
            descripcion="Mancha",
            valor_unitario_declarado=Decimal("1000"),
            valor_declarado=Decimal("1000"),
            valor_servicio=Decimal("1000"),
            operario=operario,
        )
        DanoPrenda.objects.filter(pk=dano.pk).update(creado_en=cuando, estado=estado)
        return dano

    def test_busca_por_codigo_cliente_prenda_y_operario(self):
        manana = timezone.now() + timedelta(days=1)
        pedro = User.objects.create_user(username="pedro", first_name="Pedro", last_name="Diaz", password="x", rol=User.Rol.OPERARIO)
        luis = Cliente.objects.create(documento="555", nombre_completo="Luis Perez", telefono="3")
        de_pedro = self.crear(manana, operario=pedro)
        de_luis = self.crear(manana, cliente=luis, tipo=TipoPrenda.objects.create(nombre="Pantalon"))

        for texto, esperado in (
            (de_pedro.orden.codigo.lower(), de_pedro),
            ("perez", de_luis),
            ("pantalon", de_luis),
            ("DIAZ", de_pedro),
            ("pedro camisa", de_pedro),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(self.claves(self.listar(buscar=texto)), [esperado.pk])

    def test_el_estado_filtra_y_solo_no_pagina_como_antes(self):
        manana = timezone.now() + timedelta(days=1)
        pagado = self.crear(manana, estado=DanoPrenda.Estado.PAGADO)
        pendiente = self.crear(manana - timedelta(hours=1))

        self.assertEqual(self.claves(self.listar(estado="pagado", pagina=1)), [pagado.pk])
        anterior = self.client.get(self.url, {"estado": "pendiente"}).json()
        self.assertEqual([d["id"] for d in anterior], [pendiente.pk])

    def test_el_operario_no_tiene_acceso(self):
        self.client.force_authenticate(User.objects.create_user(username="pedro", password="x", rol=User.Rol.OPERARIO))

        self.assertEqual(self.listar(pagina=1).status_code, 403)


class HistorialNovedadesApiTests(PruebasDeListaMixin, APITestCase):
    url = "/api/novedades"
    con_fecha = True
    invalidos = ({"estado": "abierta"}, {"origen": "mostrador"}, {"decision": "tirar"}, {"gravedad": "grave"})

    def setUp(self):
        self.recepcion = User.objects.create_user(
            username="rita", first_name="Rita", last_name="Lopez", password="x", rol=User.Rol.RECEPCIONISTA
        )
        self.client.force_authenticate(self.recepcion)
        self.camisa = TipoPrenda.objects.create(nombre="Camisa")
        self.numero = 0

    def crear(self, cuando, estado_orden=Orden.Estado.CON_NOVEDAD, decision=None, cliente=None, **campos):
        self.numero += 1
        orden = crear_orden(codigo=f"SW-NOV{self.numero:05d}")
        Orden.objects.filter(pk=orden.pk).update(estado=estado_orden, **({"cliente": cliente} if cliente else {}))
        prenda = Prenda.objects.create(orden=orden, tipo_prenda=campos.pop("tipo", self.camisa))
        novedad = Novedad.objects.create(
            orden=orden,
            prenda=prenda,
            descripcion=campos.pop("descripcion", "Mancha de tinta"),
            origen=campos.pop("origen", Novedad.Origen.PROCESO),
            estado_anterior=Orden.Estado.EN_PROCESO,
            decision=decision,
            **campos,
        )
        Novedad.objects.filter(pk=novedad.pk).update(creado_en=cuando)
        return novedad

    def test_sin_parametros_responde_la_lista_completa_como_antes(self):
        self.crear_varios(2)

        datos = self.listar().json()

        self.assertEqual((datos["total"], datos["pagina"], len(datos["resultados"])), (2, 1, 2))

    def test_pendiente_es_lo_mismo_que_muestra_la_bandeja(self):
        manana = timezone.now() + timedelta(days=1)
        sin_decidir = self.crear(manana)
        retenida = self.crear(manana, decision=Novedad.Decision.NO_CONTINUAR)
        cancelada = self.crear(manana, estado_orden=Orden.Estado.CANCELADA, decision=Novedad.Decision.NO_CONTINUAR)
        continuada = self.crear(manana, estado_orden=Orden.Estado.EN_PROCESO, decision=Novedad.Decision.CONTINUAR)

        estados = {r["id"]: r["estado"] for r in self.listar(pagina=1).json()["resultados"]}

        self.assertEqual(
            estados,
            {sin_decidir.pk: "pendiente", retenida.pk: "pendiente", cancelada.pk: "resuelta", continuada.pk: "resuelta"},
        )
        self.assertEqual(sorted(self.claves(self.listar(estado="pendiente"))), sorted([sin_decidir.pk, retenida.pk]))
        self.assertEqual(sorted(self.claves(self.listar(estado="resuelta"))), sorted([cancelada.pk, continuada.pk]))
        bandeja = self.client.get("/api/ordenes/novedades").json()
        self.assertEqual(
            sorted(n["id"] for o in bandeja for n in o["novedades"]), sorted([sin_decidir.pk, retenida.pk])
        )

    def test_trae_quien_decidio_y_cuando_y_la_foto(self):
        decidida_en = timezone.now()
        novedad = self.crear(
            timezone.now(),
            estado_orden=Orden.Estado.ENTREGADA,
            decision=Novedad.Decision.ENTREGAR_CON_DESCUENTO,
            decidida_por=self.recepcion,
            decidida_en=decidida_en,
            decision_observacion="Acepto el descuento",
            gravedad=Novedad.Gravedad.LEVE,
            porcentaje_descuento=Decimal("10"),
            monto_descuento=Decimal("1500"),
        )
        FotoNovedad.objects.create(novedad=novedad, contenido="aGVsbG8=", tipo="image/png", tamano=5)

        datos = self.listar(pagina=1).json()["resultados"][0]

        self.assertEqual(
            set(datos),
            {
                "id", "orden_id", "orden_codigo", "cliente_nombre", "prenda_nombre", "descripcion", "origen",
                "origen_nombre", "registrada_por", "creado_en", "foto_url", "estado", "decision", "decision_nombre",
                "decision_observacion", "decidida_por_nombre", "decidida_en", "gravedad", "porcentaje_descuento",
                "monto_descuento",
            },
        )
        self.assertEqual(
            (datos["orden_id"], datos["cliente_nombre"], datos["estado"], datos["decision_nombre"], datos["decidida_por_nombre"]),
            (novedad.orden_id, "Ana Gomez", "resuelta", "Entregar con descuento", "Rita Lopez"),
        )
        self.assertEqual((datos["porcentaje_descuento"], datos["monto_descuento"]), ("10.00", "1500.00"))
        self.assertEqual(datos["foto_url"], f"/api/novedades/{novedad.pk}/foto")
        self.assertIsNotNone(datos["decidida_en"])
        for usuario in (self.recepcion, User.objects.create_user(username="jefe", password="x", rol=User.Rol.ADMINISTRADOR)):
            self.client.force_authenticate(usuario)
            self.assertEqual(self.client.get(datos["foto_url"]).status_code, 200)

    def test_el_detalle_de_la_orden_trae_quien_decidio(self):
        novedad = self.crear(
            timezone.now(), estado_orden=Orden.Estado.EN_PROCESO, decision=Novedad.Decision.CONTINUAR,
            decidida_por=self.recepcion, decidida_en=timezone.now(),
        )

        datos = self.client.get(f"/api/ordenes/{novedad.orden_id}/novedades").json()[0]

        self.assertEqual(datos["decidida_por_nombre"], "Rita Lopez")
        self.assertIsNotNone(datos["decidida_en"])

    def test_busca_por_codigo_cliente_cedula_descripcion_y_prenda(self):
        manana = timezone.now() + timedelta(days=1)
        luis = Cliente.objects.create(documento="88776655", nombre_completo="Luis Perez", telefono="3")
        de_luis = self.crear(manana, cliente=luis, descripcion="Boton suelto", tipo=TipoPrenda.objects.create(nombre="Pantalon"))
        otra = self.crear(manana)

        for texto, esperada in (
            (otra.orden.codigo.lower(), otra),
            ("perez", de_luis),
            ("887766", de_luis),
            ("boton", de_luis),
            ("PANTALON", de_luis),
            ("ana tinta", otra),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(self.claves(self.listar(buscar=texto)), [esperada.pk])

    def test_filtra_por_origen_decision_y_gravedad(self):
        manana = timezone.now() + timedelta(days=1)
        entrega = self.crear(manana, origen=Novedad.Origen.ENTREGA, estado_orden=Orden.Estado.ENTREGADA,
                             decision=Novedad.Decision.ENTREGAR_CON_DESCUENTO, gravedad=Novedad.Gravedad.NOTORIA)
        self.crear(manana)

        self.assertEqual(self.claves(self.listar(origen="entrega")), [entrega.pk])
        self.assertEqual(self.claves(self.listar(decision="entregar_con_descuento")), [entrega.pk])
        self.assertEqual(self.claves(self.listar(gravedad="notoria")), [entrega.pk])

    def test_el_operario_no_tiene_acceso(self):
        self.client.force_authenticate(User.objects.create_user(username="pedro", password="x", rol=User.Rol.OPERARIO))

        self.assertEqual(self.listar().status_code, 403)


class ListaAlertasPaginadaApiTests(APITestCase):
    url = "/api/ordenes/alertas"

    def setUp(self):
        self.recepcion = User.objects.create_user(username="rita", password="x", rol=User.Rol.RECEPCIONISTA)
        self.client.force_authenticate(self.recepcion)
        self.numero = 0

    def orden(self, dias_de_retraso, cliente=None, operario=None):
        self.numero += 1
        orden = crear_orden(codigo=f"SW-ALE{self.numero:05d}")
        Orden.objects.filter(pk=orden.pk).update(
            estado=Orden.Estado.EN_PROCESO,
            fecha_estimada_entrega=timezone.localdate() - timedelta(days=dias_de_retraso),
            operario=operario,
            **({"cliente": cliente} if cliente else {}),
        )
        orden.refresh_from_db()
        return orden

    def codigos(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return [a["codigo"] for a in response.json()["resultados"]]

    def test_sin_parametros_responde_la_lista_completa_como_antes(self):
        self.orden(1)

        self.assertIsInstance(self.client.get(self.url).json(), list)

    def test_pagina_por_urgencia_la_mas_retrasada_primero(self):
        ordenes = [self.orden(dias) for dias in (1, 5, 3, 0, 4)]
        por_urgencia = [o.codigo for o in sorted(ordenes, key=lambda o: o.fecha_estimada_entrega)]

        datos = self.client.get(self.url, {"tamano": 2}).json()

        self.assertEqual((datos["total"], datos["paginas"]), (5, 3))
        self.assertEqual(self.codigos(tamano=2), por_urgencia[:2])
        self.assertEqual(self.codigos(tamano=2, pagina=2), por_urgencia[2:4])
        self.assertEqual(self.codigos(pagina=9), [])
        self.assertEqual(self.client.get(self.url, {"tamano": 500}).json()["tamano"], 100)

    def test_parametros_invalidos_responden_400(self):
        for params in ({"pagina": "0"}, {"tamano": "x"}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 400)

    def test_busca_por_codigo_y_cliente(self):
        luis = Cliente.objects.create(documento="555", nombre_completo="Luis Perez", telefono="3")
        de_ana = self.orden(2)
        de_luis = self.orden(1, cliente=luis)

        self.assertEqual(self.codigos(buscar=de_ana.codigo.lower()), [de_ana.codigo])
        self.assertEqual(self.codigos(buscar="luis perez"), [de_luis.codigo])
        self.assertEqual(self.codigos(buscar="ana perez"), [])

    def test_el_operario_solo_ve_las_suyas(self):
        pedro = User.objects.create_user(username="pedro", password="x", rol=User.Rol.OPERARIO)
        suya = self.orden(2, operario=pedro)
        self.orden(3)
        self.client.force_authenticate(pedro)

        self.assertEqual(self.codigos(buscar="ana"), [suya.codigo])

    def test_las_consultas_no_dependen_del_tamano_de_la_pagina(self):
        self.orden(1)
        with CaptureQueriesContext(connection) as una:
            self.client.get(self.url, {"pagina": 1})

        for dias in range(6):
            self.orden(dias)
        with self.assertNumQueries(len(una.captured_queries)):
            self.assertEqual(len(self.codigos(pagina=1)), 7)


class CanjearPuntosApiTests(CatalogoDePruebaMixin, APITestCase):
    def setUp(self):
        self.crear_catalogo()
        self.client.force_authenticate(self.recepcionista)
        # Dos prendas: 6000 + 10000 = 16000.
        self.registrar(self.prenda(self.planchado), self.prenda(self.lavado, color="rojo"))
        self.orden = Orden.objects.get()
        Cliente.objects.filter(pk=self.cliente.pk).update(puntos=500)
        self.url = f"/api/ordenes/{self.orden.pk}/canje-puntos"

    def canjear(self, puntos):
        return self.client.post(self.url, {"puntos": puntos}, format="json")

    def saldo(self):
        self.cliente.refresh_from_db()
        return self.cliente.puntos

    def sin_cambios(self):
        self.orden.refresh_from_db()
        self.assertEqual(self.saldo(), 500)
        self.assertEqual(self.orden.descuento_puntos, Decimal("0"))
        self.assertEqual(self.orden.valor_total, Decimal("16000"))
        self.assertFalse(self.orden.historial.filter(tipo_evento=Evento.CANJE_PUNTOS).exists())

    def test_descuenta_los_puntos_del_saldo_y_aplica_el_beneficio_a_la_orden(self):
        response = self.canjear(300)

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.saldo(), 200)
        self.assertEqual(Decimal(response.json()["descuento_puntos"]), Decimal("3000"))
        self.assertEqual(response.json()["puntos_canjeados"], 300)
        self.assertEqual(Decimal(response.json()["valor_total"]), Decimal("13000"))
        evento = self.orden.historial.filter(tipo_evento=Evento.CANJE_PUNTOS).get()
        self.assertEqual(evento.usuario, self.recepcionista)
        self.assertEqual(
            evento.detalle,
            "300 puntos canjeados por $3000. Saldo del cliente: 200. Nuevo total $13000.00",
        )

    def test_en_espera_el_abono_minimo_se_calcula_sobre_el_total_con_el_canje(self):
        self.canjear(300)

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.abono_requerido, Decimal("3900"))

    def test_varios_canjes_se_acumulan_en_la_orden(self):
        self.canjear(100)
        self.canjear(200)

        self.orden.refresh_from_db()
        self.assertEqual(self.saldo(), 200)
        self.assertEqual(self.orden.descuento_puntos, Decimal("3000"))

    def test_el_beneficio_se_conserva_al_agregar_prendas(self):
        self.canjear(300)

        self.client.post(
            f"/api/ordenes/{self.orden.pk}/prendas", self.prenda(self.planchado), format="json"
        )

        self.orden.refresh_from_db()
        self.assertEqual(self.orden.descuento_puntos, Decimal("3000"))
        self.assertEqual(self.orden.valor_total, Decimal("19000"))

    def test_cancelar_la_orden_devuelve_los_puntos_canjeados(self):
        self.canjear(300)
        self.canjear(100)
        self.assertEqual(self.saldo(), 100)

        response = self.client.post(
            f"/api/ordenes/{self.orden.pk}/cancelacion", {"motivo": "El cliente se retracto"}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.saldo(), 500)
        evento = self.orden.historial.filter(tipo_evento=Evento.CANCELACION).get()
        self.assertIn("Puntos devueltos al cliente: 400 (saldo 500)", evento.detalle)

    def test_devuelve_los_puntos_con_el_valor_del_punto_que_se_uso_al_canjear(self):
        self.canjear(300)

        with override_settings(PESOS_POR_PUNTO=Decimal("25")):
            self.client.post(
                f"/api/ordenes/{self.orden.pk}/cancelacion", {"motivo": "Cambio de planes"}, format="json"
            )

        self.assertEqual(self.saldo(), 500)

    def test_cancelar_sin_canje_no_toca_el_saldo(self):
        response = self.client.post(
            f"/api/ordenes/{self.orden.pk}/cancelacion", {"motivo": "Cambio de planes"}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.saldo(), 500)
        evento = self.orden.historial.filter(tipo_evento=Evento.CANCELACION).get()
        self.assertNotIn("Puntos devueltos", evento.detalle)

    def test_rechaza_canjear_mas_puntos_que_el_saldo(self):
        response = self.canjear(501)

        self.assertEqual(response.status_code, 400)
        self.assertIn("solo tiene 500 puntos", str(response.json()))
        self.sin_cambios()

    def test_no_canjea_si_la_orden_ya_esta_pagada(self):
        Pago.objects.create(orden=self.orden, monto=Decimal("16000"), metodo=Pago.Metodo.EFECTIVO)

        response = self.canjear(100)

        self.assertEqual(response.status_code, 400)
        self.assertIn("ya esta pagada", str(response.json()))
        self.sin_cambios()

    def test_el_descuento_no_puede_superar_lo_que_falta_por_pagar(self):
        Pago.objects.create(orden=self.orden, monto=Decimal("15000"), metodo=Pago.Metodo.EFECTIVO)
        Cliente.objects.filter(pk=self.cliente.pk).update(puntos=2000)

        rechazado = self.canjear(101)
        aceptado = self.canjear(100)

        self.assertEqual(rechazado.status_code, 400)
        self.assertIn("canjea maximo 100 puntos", str(rechazado.json()))
        self.assertEqual(aceptado.status_code, 200, aceptado.json())

    def test_rechaza_un_descuento_mayor_que_el_total_de_la_orden(self):
        Cliente.objects.filter(pk=self.cliente.pk).update(puntos=2000)

        response = self.canjear(1601)

        self.assertEqual(response.status_code, 400)
        self.assertIn("supera lo que falta por pagar", str(response.json()))
        self.assertEqual(self.saldo(), 2000)

    def test_datos_invalidos_no_realizan_ningun_cambio(self):
        for puntos in (None, 0, -5, "abc"):
            with self.subTest(puntos=puntos):
                datos = {} if puntos is None else {"puntos": puntos}

                response = self.client.post(self.url, datos, format="json")

                self.assertEqual(response.status_code, 400)
                self.assertIn("puntos", response.json())
        self.sin_cambios()

    def test_solo_se_canjea_en_una_orden_activa(self):
        for estado in Orden.Estado.values:
            if estado in (Orden.Estado.EN_ESPERA, Orden.Estado.RECIBIDA, Orden.Estado.CLASIFICADA):
                continue
            with self.subTest(estado=estado):
                Orden.objects.filter(pk=self.orden.pk).update(estado=estado)

                response = self.canjear(100)

                self.assertEqual(response.status_code, 400)
                self.assertIn("solo se canjean antes de", str(response.json()))
        self.assertEqual(self.saldo(), 500)

    def test_el_operario_recibe_403(self):
        operario = User.objects.create_user(username="op", password="x", rol=User.Rol.OPERARIO)
        self.client.force_authenticate(operario)

        self.assertEqual(self.canjear(100).status_code, 403)
        self.sin_cambios()

    def test_si_la_base_falla_no_se_descuentan_puntos(self):
        with mock.patch(
            "ordenes.views.registrar_evento", side_effect=OperationalError("sin conexion")
        ), self.assertLogs("ordenes.historial", level="ERROR"):
            response = self.canjear(300)

        self.assertEqual(response.status_code, 503)
        self.sin_cambios()
