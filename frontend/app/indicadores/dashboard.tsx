"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import {
  getCalificacionesIndicador,
  getClientesDeClasificacion,
  getClientesFrecuentes,
  getClientesInactivos,
  getIndicadoresFidelizacion,
  getOrdenesDeEstado,
  getOrdenesLista,
  getOrdenesPorEstado,
  getPromocionesDelDashboard,
  getServiciosYPrendas,
  getVentas,
  type CalificacionesIndicador,
  type Cliente,
  type ClienteInactivo,
  type ClientesFrecuentes,
  type EstadoOrden,
  type FiltroIndicador,
  type IndicadoresFidelizacion,
  type Orden,
  type OrdenesPorEstado,
  type Pagina,
  type Promocion,
  type Rol,
  type ServiciosYPrendas,
  type Ventas,
  type VentaDeOrden,
} from "@/lib/api";
import { formatCOP, formatFecha } from "@/lib/format";
import { ClayButton, ClayCard, ClayField, ClayInput } from "../components/ui/clay";
import { CargandoOError, leer, useCargaPorClave, type Datos } from "./carga";
import { PanelClientes, PanelInactivos, PanelOrdenes, PanelPromociones } from "./detalles";
import { BarrasHorizontales, BarrasVerticales, Dona, EnlaceBarra, type Barra, type Parte } from "./graficos";

const COLOR_CLASIFICACION: Record<Cliente["clasificacion"], string> = {
  Ocasional: "var(--sw-viz-1)",
  Frecuente: "var(--sw-viz-2)",
  VIP: "var(--sw-viz-3)",
};

const MAX_PARTES_DE_DONA = 7;

function hoyIso() {
  const hoy = new Date();
  return new Date(hoy.getTime() - hoy.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function mesDeHoy() {
  return hoyIso().slice(0, 7);
}

function etiquetaCorta(fecha: string, posicion: number, cantidad: number) {
  const dia = Number(fecha.slice(8, 10));
  if (cantidad <= 10) {
    const mes = new Date(`${fecha}T00:00:00`).toLocaleDateString("es-CO", { month: "short" }).replace(".", "");
    return `${dia} ${mes}`;
  }
  if (cantidad <= 31) return String(dia);
  const salto = Math.ceil(cantidad / 15);
  return posicion % salto === 0 ? String(dia) : "";
}

function aPartes(items: { id: number; nombre: string; cantidad: number; valor: string }[]): Parte[] {
  const principales = items.length > MAX_PARTES_DE_DONA ? items.slice(0, MAX_PARTES_DE_DONA - 1) : items;
  const partes: Parte[] = principales.map((item, i) => ({
    clave: String(item.id),
    etiqueta: item.nombre,
    valor: item.cantidad,
    detalle: `${item.cantidad} · ${formatCOP(item.valor)}`,
    color: `var(--sw-viz-${i + 1})`,
  }));
  const resto = items.slice(principales.length);
  if (resto.length > 0) {
    partes.push({
      clave: "otros",
      etiqueta: "Otros",
      valor: resto.reduce((suma, item) => suma + item.cantidad, 0),
      detalle: `${resto.reduce((suma, item) => suma + item.cantidad, 0)} · ${formatCOP(
        resto.reduce((suma, item) => suma + Number(item.valor), 0),
      )}`,
      color: "var(--sw-ink-soft)",
    });
  }
  return partes;
}

type OrdenConValor = { id: number; codigo: string; valor: string };

/** Cada orden con valor positivo recibe su porcion en la dona, en el mismo orden; las que pasan del
 * tope se juntan en gris y las que no suman (una devolucion) quedan sin color. */
function coloresDeOrdenes(ordenes: OrdenConValor[]): Map<number, string> {
  const colores = new Map<number, string>();
  const positivas = ordenes.filter((o) => Number(o.valor) > 0);
  positivas.forEach((o, i) => {
    const sobra = positivas.length > MAX_PARTES_DE_DONA && i >= MAX_PARTES_DE_DONA - 1;
    colores.set(o.id, sobra ? "var(--sw-ink-soft)" : `var(--sw-viz-${i + 1})`);
  });
  return colores;
}

function partesDeOrdenes(ordenes: OrdenConValor[]): Parte[] {
  const conValor = ordenes.filter((o) => Number(o.valor) > 0);
  const principales = conValor.length > MAX_PARTES_DE_DONA ? conValor.slice(0, MAX_PARTES_DE_DONA - 1) : conValor;
  const colores = coloresDeOrdenes(ordenes);
  const partes: Parte[] = principales.map((o) => ({
    clave: String(o.id),
    etiqueta: o.codigo,
    valor: Number(o.valor),
    detalle: formatCOP(o.valor),
    color: colores.get(o.id) ?? "var(--sw-ink-soft)",
  }));
  const resto = conValor.slice(principales.length);
  if (resto.length > 0) {
    const valor = resto.reduce((suma, o) => suma + Number(o.valor), 0);
    partes.push({
      clave: "otras",
      etiqueta: `Otras ${resto.length} ordenes`,
      valor,
      detalle: formatCOP(valor),
      color: "var(--sw-ink-soft)",
    });
  }
  return partes;
}

type FilaOrden = { id: number; codigo: string; secundario: string; concepto?: string; derecha: string; color?: string };

function ListaDeOrdenes({ filas }: { filas: FilaOrden[] }) {
  return (
    <ul className="m-0 flex list-none flex-col divide-y divide-(--sw-hairline) p-0 text-sm">
      {filas.map((fila) => (
        <li key={fila.id}>
          <Link
            href={`/ordenes/${fila.id}`}
            className="flex items-center justify-between gap-4 rounded-md px-1 py-2 hover:bg-(--sw-guias)"
          >
            <span className="flex min-w-0 items-center gap-3">
              {fila.color !== "" && (
                <span
                  className={`size-3 shrink-0 rounded-sm ${fila.color ? "" : "border border-(--sw-hairline)"}`}
                  style={fila.color ? { background: fila.color } : undefined}
                  aria-hidden
                />
              )}
              <span className="min-w-0">
                <span className="block truncate font-semibold text-(--sw-ink) underline">{fila.codigo}</span>
                <span className="block truncate text-xs text-(--sw-ink-soft)">{fila.secundario}</span>
                {fila.concepto && (
                  <span className="block truncate text-xs font-semibold text-(--sw-ink-soft)">{fila.concepto}</span>
                )}
              </span>
            </span>
            <span className="shrink-0 font-semibold text-(--sw-ink) tabular-nums">{fila.derecha}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

const PRIMERAS = 5;
const POR_VEZ = 20;

function coincide(texto: string, buscado: string) {
  const palabras = buscado.toLowerCase().split(/\s+/).filter(Boolean);
  const base = texto.toLowerCase();
  return palabras.every((palabra) => base.includes(palabra));
}

function VerMas({ restantes, onClick }: { restantes: number; onClick: () => void }) {
  if (restantes <= 0) return null;
  return (
    <button
      type="button"
      onClick={onClick}
      className="mt-3 cursor-pointer text-sm font-semibold text-(--sw-ink) underline outline-none focus-visible:ring-2 focus-visible:ring-(--sw-viz-1)"
    >
      Ver mas ({restantes} mas)
    </button>
  );
}

function VentaPorOrden({ ordenes }: { ordenes: VentaDeOrden[] }) {
  const router = useRouter();
  const [buscar, setBuscar] = useState("");
  const [visibles, setVisibles] = useState(PRIMERAS);
  const colores = coloresDeOrdenes(ordenes);
  const filtradas = ordenes.filter((o) => coincide(`${o.codigo} ${o.cliente} ${o.documento ?? ""}`, buscar));

  return (
    <>
      <div className="mt-5 grid grid-cols-1 items-start gap-8 md:grid-cols-[auto_1fr]">
        <Dona
          descripcion="Lo que entro por cada orden este dia"
          sinLeyenda
          centro={{ valor: String(ordenes.length), etiqueta: ordenes.length === 1 ? "orden" : "ordenes" }}
          partes={partesDeOrdenes(ordenes)}
          onElegir={(clave) => {
            if (clave !== "otras") router.push(`/ordenes/${clave}`);
          }}
        />
        <div>
          <div className="max-w-md">
            <ClayInput
              type="search"
              value={buscar}
              placeholder="Buscar por nombre, cedula o numero de orden"
              aria-label="Buscar por nombre, cedula o numero de orden"
              onChange={(e) => {
                setBuscar(e.target.value);
                setVisibles(PRIMERAS);
              }}
            />
          </div>
          {filtradas.length === 0 ? (
            <p className="mt-4 text-sm text-(--sw-ink-soft)">Ninguna orden coincide con la busqueda.</p>
          ) : (
            <div className="mt-2">
              <ListaDeOrdenes
                filas={filtradas.slice(0, visibles).map((o) => ({
                  id: o.id,
                  codigo: o.codigo,
                  secundario: o.cliente,
                  concepto: o.concepto,
                  derecha: formatCOP(o.valor),
                  color: colores.get(o.id),
                }))}
              />
              <VerMas
                restantes={filtradas.length - visibles}
                onClick={() => setVisibles((actual) => actual + POR_VEZ)}
              />
            </div>
          )}
        </div>
      </div>
      <p className="mt-4 text-xs text-(--sw-ink-soft)">
        Cada orden muestra lo que entro a caja este dia y por que. Sumadas dan la venta total del dia.
      </p>
    </>
  );
}

function Dato({ etiqueta, children }: { etiqueta: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-semibold tracking-wide text-(--sw-ink-soft) uppercase">{etiqueta}</dt>
      <dd className="mt-1 text-xl font-black text-(--sw-ink) tabular-nums">{children}</dd>
    </div>
  );
}

function DatoConClic({
  etiqueta,
  activo,
  onClick,
  children,
}: {
  etiqueta: string;
  activo: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <Dato etiqueta={etiqueta}>
      <button
        type="button"
        aria-pressed={activo}
        onClick={onClick}
        className={`cursor-pointer rounded-md px-1 text-left underline decoration-dotted underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-(--sw-viz-1) ${
          activo ? "bg-(--sw-guias)" : "hover:bg-(--sw-guias)"
        }`}
      >
        {children}
      </button>
    </Dato>
  );
}

function Tarjeta({ titulo, datos, children }: { titulo: string; datos: Datos<unknown>; children: ReactNode }) {
  const lista = datos === "cargando" || datos === "error" || datos === null;
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">{titulo}</h2>
      {lista ? (
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      ) : (
        children
      )}
    </ClayCard>
  );
}

function VentasCard({ datos }: { datos: Datos<Ventas> }) {
  return (
    <Tarjeta
      titulo={typeof datos === "object" && datos?.periodo.tipo === "dia" ? "Venta total del dia" : "Ventas"}
      datos={datos}
    >
      {typeof datos === "object" && datos !== null && (
        <>
          <p className="mt-3 text-3xl font-black text-(--sw-ink) tabular-nums">{formatCOP(datos.total)}</p>
          {datos.sin_datos ? (
            <p className="mt-2 text-sm text-(--sw-ink-soft)">No hay ventas registradas en este periodo.</p>
          ) : datos.periodo.tipo === "dia" ? (
            <VentaPorOrden ordenes={datos.por_orden ?? []} />
          ) : (
            <>
              <div className="mt-4">
                <BarrasVerticales
                  descripcion="Ventas por dia del periodo"
                  formatoEje={(valor) => formatCOP(valor)}
                  datos={datos.por_dia.map((fila, i) => ({
                    clave: fila.fecha,
                    etiqueta: formatFecha(fila.fecha),
                    corta: etiquetaCorta(fila.fecha, i, datos.por_dia.length),
                    valor: Number(fila.total),
                    detalle: formatCOP(fila.total),
                  }))}
                />
              </div>
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer font-semibold text-(--sw-ink)">Ver detalle por dia</summary>
                <ul className="mt-2 flex flex-col gap-1 text-(--sw-ink-soft)">
                  {datos.por_dia.map((fila) => (
                    <li key={fila.fecha} className="flex justify-between gap-4">
                      <span>{formatFecha(fila.fecha)}</span>
                      <span className="font-semibold text-(--sw-ink) tabular-nums">{formatCOP(fila.total)}</span>
                    </li>
                  ))}
                </ul>
              </details>
            </>
          )}
        </>
      )}
    </Tarjeta>
  );
}

function ChipDeEstado({ activo, onClick, children }: { activo: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={activo}
      onClick={onClick}
      className={`cursor-pointer rounded-full border px-3 py-1 text-xs font-semibold outline-none focus-visible:ring-2 focus-visible:ring-(--sw-viz-1) ${
        activo
          ? "border-(--sw-ink) bg-(--sw-ink) text-(--sw-surface)"
          : "border-(--sw-hairline) text-(--sw-ink) hover:bg-(--sw-guias)"
      }`}
    >
      {children}
    </button>
  );
}

function OrdenesCard({ filtro, clave }: { filtro: FiltroIndicador; clave: string }) {
  const router = useRouter();
  const [elegido, setElegido] = useState<EstadoOrden | "todas">("todas");
  const [escrito, setEscrito] = useState("");
  const [buscado, setBuscado] = useState("");
  const [limite, setLimite] = useState(PRIMERAS);
  const [conteo, setConteo] = useState<Datos<OrdenesPorEstado>>("cargando");
  const [pagina, setPagina] = useState<Datos<Pagina<Orden>>>("cargando");

  useEffect(() => {
    let cancelado = false;
    leer<OrdenesPorEstado>(getOrdenesPorEstado(filtro)).then((datos) => {
      if (!cancelado) setConteo(datos);
    });
    return () => {
      cancelado = true;
    };
    // `clave` identifica el filtro; el objeto se recrea en cada render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clave]);

  useEffect(() => {
    let cancelado = false;
    leer<Pagina<Orden>>(getOrdenesLista(elegido === "todas" ? "" : elegido, buscado, limite, filtro)).then((datos) => {
      if (!cancelado) setPagina(datos);
    });
    return () => {
      cancelado = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [elegido, buscado, limite, clave]);

  function elegir(estado: EstadoOrden | "todas") {
    setElegido(estado);
    setLimite(PRIMERAS);
  }

  const cargada = typeof pagina === "object" && pagina !== null;
  const ordenes = cargada ? pagina.resultados : [];
  const valores = ordenes.map((o) => ({ id: o.id, codigo: o.codigo, valor: o.valor_total }));
  const colores = coloresDeOrdenes(valores);
  const restantes = cargada ? pagina.total - ordenes.length : 0;

  return (
    <Tarjeta titulo="Ordenes" datos={conteo}>
      {typeof conteo === "object" && conteo !== null && (
        <>
          <p className="mt-1 text-xs text-(--sw-ink-soft)">
            Ordenes recibidas en el periodo elegido, segun su estado actual. Clasificalas por estado, busca una o toca
            una para abrirla.
          </p>
          <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Clasificar por estado">
            <ChipDeEstado activo={elegido === "todas"} onClick={() => elegir("todas")}>
              Todas · {conteo.total}
            </ChipDeEstado>
            {conteo.estados.map((e) => (
              <ChipDeEstado key={e.estado} activo={elegido === e.estado} onClick={() => elegir(e.estado)}>
                {e.estado} · {e.ordenes}
              </ChipDeEstado>
            ))}
          </div>
          <div className="mt-5 grid grid-cols-1 items-start gap-8 md:grid-cols-[auto_1fr]">
            {elegido === "todas" ? (
              <Dona
                descripcion="Ordenes por estado"
                centro={{ valor: String(conteo.total), etiqueta: conteo.total === 1 ? "orden" : "ordenes" }}
                partes={conteo.estados
                  .filter((e) => e.ordenes > 0)
                  .map((e, i) => ({
                    clave: e.estado,
                    etiqueta: e.estado,
                    valor: e.ordenes,
                    color: `var(--sw-viz-${(i % MAX_PARTES_DE_DONA) + 1})`,
                  }))}
                onElegir={(clave) => elegir(clave as EstadoOrden)}
              />
            ) : (
              <Dona
                descripcion={`Valor de las ordenes en estado ${elegido}`}
                sinLeyenda
                centro={{ valor: String(cargada ? pagina.total : 0), etiqueta: "ordenes" }}
                partes={partesDeOrdenes(valores)}
                onElegir={(clave) => {
                  if (clave !== "otras") router.push(`/ordenes/${clave}`);
                }}
              />
            )}
            <div>
              <form
                className="flex max-w-md gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  setBuscado(escrito.trim());
                  setLimite(PRIMERAS);
                }}
              >
                <ClayInput
                  type="search"
                  value={escrito}
                  placeholder="Buscar por nombre, cedula o numero de orden"
                  aria-label="Buscar ordenes por nombre, cedula o numero de orden"
                  onChange={(e) => setEscrito(e.target.value)}
                />
                <ClayButton type="submit" variant="secundario">
                  Buscar
                </ClayButton>
              </form>
              {!cargada ? (
                <div className="mt-4">
                  <CargandoOError datos={pagina} />
                </div>
              ) : ordenes.length === 0 ? (
                <p className="mt-4 text-sm text-(--sw-ink-soft)">No hay ordenes con ese estado y esa busqueda.</p>
              ) : (
                <div className="mt-2">
                  <ListaDeOrdenes
                    filas={ordenes.map((o) => ({
                      id: o.id,
                      codigo: o.codigo,
                      secundario: elegido === "todas" ? `${o.cliente_nombre} · ${o.estado}` : o.cliente_nombre,
                      derecha: formatCOP(o.valor_total),
                      color: elegido === "todas" ? "" : colores.get(o.id),
                    }))}
                  />
                  {limite < 100 ? (
                    <VerMas restantes={restantes} onClick={() => setLimite((actual) => actual + POR_VEZ)} />
                  ) : (
                    restantes > 0 && (
                      <p className="mt-3 text-xs text-(--sw-ink-soft)">
                        Se muestran {ordenes.length} de {pagina.total}. Usa el buscador para acotar.
                      </p>
                    )
                  )}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </Tarjeta>
  );
}

function ServiciosYPrendasCard({ datos }: { datos: Datos<ServiciosYPrendas> }) {
  return (
    <Tarjeta titulo="Servicios y prendas" datos={datos}>
      {typeof datos === "object" && datos !== null && (
        <>
          {datos.sin_datos ? (
            <p className="mt-3 text-sm text-(--sw-ink-soft)">No hay ordenes recibidas en este periodo.</p>
          ) : (
            <div className="mt-4 grid grid-cols-1 gap-8 lg:grid-cols-2">
              <div>
                <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Servicios</h3>
                <div className="mt-3">
                  <Dona
                    descripcion="Servicios mas solicitados"
                    centro={{
                      valor: String(datos.servicios.reduce((suma, s) => suma + s.cantidad, 0)),
                      etiqueta: "servicios",
                    }}
                    partes={aPartes(datos.servicios)}
                  />
                </div>
              </div>
              <div>
                <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Tipos de prenda</h3>
                <div className="mt-3">
                  <Dona
                    descripcion="Tipos de prenda mas recibidos"
                    centro={{
                      valor: String(datos.tipos_de_prenda.reduce((suma, t) => suma + t.cantidad, 0)),
                      etiqueta: "prendas",
                    }}
                    partes={aPartes(datos.tipos_de_prenda)}
                  />
                </div>
              </div>
            </div>
          )}
          <p className="mt-4 text-xs text-(--sw-ink-soft)">{datos.nota}</p>
        </>
      )}
    </Tarjeta>
  );
}

function ClientesFrecuentesCard({ datos }: { datos: Datos<ClientesFrecuentes> }) {
  return (
    <Tarjeta titulo="Clientes mas frecuentes" datos={datos}>
      {typeof datos === "object" &&
        datos !== null &&
        (datos.sin_datos ? (
          <p className="mt-3 text-sm text-(--sw-ink-soft)">No hay ordenes en este periodo.</p>
        ) : (
          <div className="mt-4">
            <BarrasHorizontales
              descripcion="Clientes con mas ordenes, del mas frecuente al menos"
              numerar
              datos={datos.clientes.map<Barra>((c) => ({
                clave: String(c.id),
                etiqueta: c.nombre_completo,
                valor: c.ordenes,
                detalle: `${c.ordenes} ${c.ordenes === 1 ? "orden" : "ordenes"}`,
                href: `/clientes/${c.id}/ordenes`,
              }))}
              nombre={(barra) => <EnlaceBarra href={barra.href}>{barra.etiqueta}</EnlaceBarra>}
            />
          </div>
        ))}
    </Tarjeta>
  );
}

function OrdenesPorEstadoCard({
  datos,
  elegido,
  onElegir,
  detalle,
}: {
  datos: Datos<OrdenesPorEstado>;
  elegido: EstadoOrden | null;
  onElegir: (estado: EstadoOrden) => void;
  detalle: ReactNode;
}) {
  return (
    <Tarjeta titulo="Ordenes por estado" datos={datos}>
      {typeof datos === "object" && datos !== null && (
        <>
          <p className="mt-1 text-xs text-(--sw-ink-soft)">
            {datos.total} en total. Toca un estado para ver sus ordenes.
          </p>
          <div className="mt-3">
            <BarrasHorizontales
              descripcion="Ordenes por estado"
              color="var(--sw-viz-2)"
              elegida={elegido}
              onElegir={(clave) => onElegir(clave as EstadoOrden)}
              datos={datos.estados.map((fila) => ({
                clave: fila.estado,
                etiqueta: fila.estado,
                valor: fila.ordenes,
                detalle: String(fila.ordenes),
              }))}
            />
          </div>
          {detalle}
        </>
      )}
    </Tarjeta>
  );
}

type PanelFidelizacion = "promociones" | "inactivos" | null;

function FidelizacionCard({
  datos,
  panel,
  onPanel,
  clasificacion,
  onClasificacion,
  detalle,
}: {
  datos: Datos<IndicadoresFidelizacion>;
  panel: PanelFidelizacion;
  onPanel: (panel: Exclude<PanelFidelizacion, null>) => void;
  clasificacion: Cliente["clasificacion"] | null;
  onClasificacion: (clasificacion: Cliente["clasificacion"]) => void;
  detalle: ReactNode;
}) {
  return (
    <Tarjeta titulo="Fidelizacion" datos={datos}>
      {typeof datos === "object" && datos !== null && (
        <>
          <dl className="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <DatoConClic
              etiqueta="Promociones vigentes"
              activo={panel === "promociones"}
              onClick={() => onPanel("promociones")}
            >
              {datos.promociones_vigentes}
            </DatoConClic>
            <Dato etiqueta="Puntos por inactividad (periodo)">{datos.puntos_por_inactividad}</Dato>
            {datos.clientes_inactivos === null ? (
              <DatoConClic
                etiqueta="Clientes inactivos"
                activo={panel === "inactivos"}
                onClick={() => onPanel("inactivos")}
              >
                <span className="text-sm font-normal">Sin reglas configuradas</span>
              </DatoConClic>
            ) : (
              <DatoConClic
                etiqueta="Clientes inactivos"
                activo={panel === "inactivos"}
                onClick={() => onPanel("inactivos")}
              >
                {datos.clientes_inactivos}
              </DatoConClic>
            )}
          </dl>
          {(panel === "promociones" || panel === "inactivos") && detalle}

          <h3 className="mt-6 text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">
            Clientes por clasificacion
          </h3>
          <p className="mt-1 text-xs text-(--sw-ink-soft)">Toca una clasificacion para ver sus clientes.</p>
          <div className="mt-3">
            <Dona
              descripcion="Clientes por clasificacion"
              centro={{
                valor: String(datos.clientes_por_clasificacion.reduce((suma, fila) => suma + fila.clientes, 0)),
                etiqueta: "clientes",
              }}
              elegida={clasificacion}
              onElegir={(clave) => onClasificacion(clave as Cliente["clasificacion"])}
              partes={datos.clientes_por_clasificacion.map((fila) => ({
                clave: fila.clasificacion,
                etiqueta: fila.clasificacion,
                valor: fila.clientes,
                color: COLOR_CLASIFICACION[fila.clasificacion],
              }))}
            />
          </div>
          {clasificacion && detalle}
        </>
      )}
    </Tarjeta>
  );
}

function CalificacionesCard({ datos }: { datos: Datos<CalificacionesIndicador> }) {
  return (
    <Tarjeta titulo="Calificaciones" datos={datos}>
      {typeof datos === "object" &&
        datos !== null &&
        (datos.sin_datos ? (
          <p className="mt-3 text-sm text-(--sw-ink-soft)">No hay calificaciones en este periodo.</p>
        ) : (
          <>
            <div className="mt-3 flex flex-wrap items-baseline gap-x-6 gap-y-1">
              <p className="text-3xl font-black text-(--sw-ink) tabular-nums">
                {datos.promedio?.toLocaleString("es-CO")} <span className="text-base font-semibold">de 5</span>
              </p>
              <p className="text-sm text-(--sw-ink-soft)">
                {datos.total} {datos.total === 1 ? "calificacion" : "calificaciones"} en el periodo
              </p>
            </div>
            <div className="mt-4">
              <BarrasHorizontales
                descripcion="Clientes que dieron cada calificacion, de 1 a 5 estrellas"
                color="var(--sw-viz-4)"
                datos={datos.estrellas.map((fila) => ({
                  clave: String(fila.estrellas),
                  etiqueta: `${fila.estrellas} ${fila.estrellas === 1 ? "estrella" : "estrellas"}`,
                  valor: fila.cantidad,
                  detalle: `${fila.cantidad} ${fila.cantidad === 1 ? "cliente" : "clientes"} · ${fila.porcentaje.toLocaleString("es-CO")}%`,
                }))}
              />
            </div>
          </>
        ))}
    </Tarjeta>
  );
}

export default function IndicadoresDashboard({ rol }: { rol: Rol }) {
  const esAdministrador = rol === "administrador";
  const [modo, setModo] = useState<"dia" | "mes" | "rango">("dia");
  const [dia, setDia] = useState(hoyIso());
  const [mes, setMes] = useState(mesDeHoy());
  const [desde, setDesde] = useState(hoyIso());
  const [hasta, setHasta] = useState(hoyIso());
  const [estadoElegido, setEstadoElegido] = useState<EstadoOrden | null>(null);
  const [clasificacionElegida, setClasificacionElegida] = useState<Cliente["clasificacion"] | null>(null);
  const [panelFidelizacion, setPanelFidelizacion] = useState<PanelFidelizacion>(null);

  const rangoInvalido = modo === "rango" && (!desde || !hasta || desde > hasta);
  const filtro: FiltroIndicador = modo === "dia" ? { dia } : modo === "mes" ? { mes } : { desde, hasta };
  const claveFiltro = modo === "dia" ? `dia:${dia}` : modo === "mes" ? `mes:${mes}` : `rango:${desde}:${hasta}`;
  const claveAdmin = esAdministrador ? claveFiltro : "";
  const hayPeriodo = esAdministrador && !rangoInvalido;

  const ventas = useCargaPorClave<Ventas>(claveFiltro, () =>
    rangoInvalido ? Promise.resolve("error") : leer(getVentas(filtro)),
  );
  const serviciosYPrendas = useCargaPorClave<ServiciosYPrendas>(claveAdmin, () =>
    hayPeriodo ? leer(getServiciosYPrendas(filtro)) : Promise.resolve("cargando"),
  );
  const clientesFrecuentes = useCargaPorClave<ClientesFrecuentes>(claveAdmin, () =>
    hayPeriodo ? leer(getClientesFrecuentes(filtro)) : Promise.resolve("cargando"),
  );
  const fidelizacion = useCargaPorClave<IndicadoresFidelizacion>(claveAdmin, () =>
    hayPeriodo ? leer(getIndicadoresFidelizacion(filtro)) : Promise.resolve("cargando"),
  );
  const calificaciones = useCargaPorClave<CalificacionesIndicador>(claveAdmin, () =>
    hayPeriodo ? leer(getCalificacionesIndicador(filtro)) : Promise.resolve("cargando"),
  );
  const ordenesPorEstado = useCargaPorClave<OrdenesPorEstado>(esAdministrador ? "ordenes-por-estado" : "", () =>
    esAdministrador ? leer(getOrdenesPorEstado()) : Promise.resolve("cargando"),
  );

  const ordenesDelEstado = useCargaPorClave<Pagina<Orden>>(estadoElegido ? `estado:${estadoElegido}` : "", () =>
    estadoElegido ? leer(getOrdenesDeEstado(estadoElegido)) : Promise.resolve(null),
  );
  const clientesDeLaClasificacion = useCargaPorClave<Pagina<Cliente>>(
    clasificacionElegida ? `clasificacion:${clasificacionElegida}` : "",
    () => (clasificacionElegida ? leer(getClientesDeClasificacion(clasificacionElegida)) : Promise.resolve(null)),
  );
  const promociones = useCargaPorClave<Promocion[]>(panelFidelizacion === "promociones" ? "promociones" : "", () =>
    panelFidelizacion === "promociones" ? leer(getPromocionesDelDashboard()) : Promise.resolve(null),
  );
  const inactivos = useCargaPorClave<ClienteInactivo[] | "sin-reglas">(
    panelFidelizacion === "inactivos" ? "inactivos" : "",
    async () => {
      if (panelFidelizacion !== "inactivos") return null;
      const response = await getClientesInactivos().catch(() => null);
      if (!response) return "error";
      if (response.status === 409) return "sin-reglas";
      if (!response.ok) return "error";
      return (await response.json().catch(() => null)) as ClienteInactivo[] | null;
    },
  );

  function alternarEstado(estado: EstadoOrden) {
    setEstadoElegido((actual) => (actual === estado ? null : estado));
  }

  function alternarClasificacion(clasificacion: Cliente["clasificacion"]) {
    setPanelFidelizacion(null);
    setClasificacionElegida((actual) => (actual === clasificacion ? null : clasificacion));
  }

  function alternarPanel(panel: Exclude<PanelFidelizacion, null>) {
    setClasificacionElegida(null);
    setPanelFidelizacion((actual) => (actual === panel ? null : panel));
  }

  const detalleFidelizacion = clasificacionElegida ? (
    <PanelClientes
      clasificacion={clasificacionElegida}
      datos={clientesDeLaClasificacion}
      onCerrar={() => setClasificacionElegida(null)}
    />
  ) : panelFidelizacion === "promociones" ? (
    <PanelPromociones datos={promociones} onCerrar={() => setPanelFidelizacion(null)} />
  ) : panelFidelizacion === "inactivos" ? (
    <PanelInactivos datos={inactivos} onCerrar={() => setPanelFidelizacion(null)} />
  ) : null;

  return (
    <div className="flex flex-col gap-6">
      {
        <ClayCard>
          <div className="flex flex-wrap items-end gap-4">
            <div className="flex gap-2">
              <ClayButton
                type="button"
                variant={modo === "dia" ? "primario" : "secundario"}
                onClick={() => setModo("dia")}
              >
                Por dia
              </ClayButton>
              <ClayButton
                type="button"
                variant={modo === "mes" ? "primario" : "secundario"}
                onClick={() => setModo("mes")}
              >
                Por mes
              </ClayButton>
              {esAdministrador && (
                <ClayButton
                  type="button"
                  variant={modo === "rango" ? "primario" : "secundario"}
                  onClick={() => setModo("rango")}
                >
                  Por rango
                </ClayButton>
              )}
            </div>
            {modo === "dia" ? (
              <>
                <ClayField label="Dia">
                  <ClayInput type="date" value={dia} max={hoyIso()} onChange={(e) => setDia(e.target.value)} />
                </ClayField>
              </>
            ) : modo === "mes" ? (
              <ClayField label="Mes">
                <ClayInput type="month" value={mes} max={mesDeHoy()} onChange={(e) => setMes(e.target.value)} />
              </ClayField>
            ) : (
              <>
                <ClayField label="Desde">
                  <ClayInput type="date" value={desde} max={hoyIso()} onChange={(e) => setDesde(e.target.value)} />
                </ClayField>
                <ClayField label="Hasta">
                  <ClayInput type="date" value={hasta} max={hoyIso()} onChange={(e) => setHasta(e.target.value)} />
                </ClayField>
              </>
            )}
          </div>
          {rangoInvalido && (
            <p role="alert" className="mt-3 text-sm text-(--sw-danger)">
              Elige las dos fechas y que &quot;Desde&quot; no sea posterior a &quot;Hasta&quot;.
            </p>
          )}
        </ClayCard>
      }

      <VentasCard datos={ventas} />

      <OrdenesCard filtro={filtro} clave={claveFiltro} />

      {esAdministrador && (
        <>
          <ServiciosYPrendasCard datos={serviciosYPrendas} />
          <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
            <ClientesFrecuentesCard datos={clientesFrecuentes} />
            <OrdenesPorEstadoCard
              datos={ordenesPorEstado}
              elegido={estadoElegido}
              onElegir={alternarEstado}
              detalle={
                estadoElegido && (
                  <PanelOrdenes
                    estado={estadoElegido}
                    datos={ordenesDelEstado}
                    onCerrar={() => setEstadoElegido(null)}
                  />
                )
              }
            />
          </div>
          <FidelizacionCard
            datos={fidelizacion}
            panel={panelFidelizacion}
            onPanel={alternarPanel}
            clasificacion={clasificacionElegida}
            onClasificacion={alternarClasificacion}
            detalle={detalleFidelizacion}
          />
          <CalificacionesCard datos={calificaciones} />
        </>
      )}
    </div>
  );
}
