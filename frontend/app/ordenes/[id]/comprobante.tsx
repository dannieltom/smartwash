import type { Comprobante, LineaPrendaComprobante, PagoComprobante } from "@/lib/api";
import { formatCOP } from "@/lib/format";
import { ClayBadge, ClayCard } from "../../components/ui/clay";
import { fechaYHora } from "../../rastrear-pedido/linea-tiempo";

const TITULO: Record<Comprobante["tipo"], string> = {
  abono: "Comprobante de abono",
  entrega: "Comprobante de entrega",
};

function Prenda({ prenda, observaciones }: { prenda: LineaPrendaComprobante; observaciones?: string[] }) {
  return (
    <li className="flex flex-col gap-1 border-t border-(--sw-hairline) py-2 text-sm first:border-t-0 first:pt-0">
      <div className="flex justify-between gap-4">
        <span className="text-(--sw-ink)">
          {prenda.cantidad} × {prenda.tipo_prenda}
          {prenda.material && <span className="text-(--sw-ink-soft)"> · {prenda.material}</span>}
        </span>
        <span className="font-semibold text-(--sw-ink) tabular-nums">{formatCOP(prenda.valor)}</span>
      </div>
      <p className="text-xs text-(--sw-ink-soft)">
        {prenda.servicios.map((s) => `${s.servicio} (${formatCOP(s.valor)})`).join(" · ")}
      </p>
      {observaciones && observaciones.length > 0 && (
        <p className="text-xs text-(--sw-ink-soft)">{observaciones.join(" · ")}</p>
      )}
    </li>
  );
}

function Dato({ etiqueta, valor }: { etiqueta: string; valor: string }) {
  return (
    <div>
      <dt className="text-xs font-semibold tracking-wide text-(--sw-ink-soft) uppercase">{etiqueta}</dt>
      <dd className="mt-1 font-semibold text-(--sw-ink) tabular-nums">{valor}</dd>
    </div>
  );
}

function Encabezado({ comprobante }: { comprobante: Comprobante }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-xs font-extrabold tracking-[0.08em] text-(--sw-ink-soft) uppercase">
        {TITULO[comprobante.tipo]}
      </p>
      <ClayBadge>{fechaYHora(comprobante.generado_en)}</ClayBadge>
    </div>
  );
}

function Pagos({ pagos }: { pagos: PagoComprobante[] }) {
  if (pagos.length === 0) return null;
  return (
    <ul className="mt-4 flex flex-col gap-1 text-xs text-(--sw-ink-soft)">
      {pagos.map((pago, i) => (
        <li key={i}>
          {pago.metodo}: {formatCOP(pago.monto)}
          {pago.fecha && ` · ${fechaYHora(pago.fecha)}`}
        </li>
      ))}
    </ul>
  );
}

function ComprobanteDeAbono({ comprobante }: { comprobante: Extract<Comprobante, { tipo: "abono" }> }) {
  const { contenido } = comprobante;
  return (
    <ClayCard>
      <Encabezado comprobante={comprobante} />
      <ul className="mt-3">
        {contenido.prendas.map((prenda, i) => (
          <Prenda key={i} prenda={prenda} />
        ))}
      </ul>
      <dl className="mt-4 grid grid-cols-2 gap-4 border-t border-(--sw-hairline) pt-4 sm:grid-cols-3">
        <Dato etiqueta="Subtotal" valor={formatCOP(contenido.subtotal)} />
        <Dato etiqueta="Descuento" valor={formatCOP(contenido.descuento)} />
        <Dato etiqueta="Total" valor={formatCOP(contenido.total_servicio)} />
        <Dato etiqueta="Pagado" valor={formatCOP(contenido.total_pagado)} />
        <Dato etiqueta="Saldo pendiente" valor={formatCOP(contenido.saldo_pendiente)} />
      </dl>
      <Pagos pagos={contenido.pagos} />
    </ClayCard>
  );
}

function ComprobanteDeEntrega({ comprobante }: { comprobante: Extract<Comprobante, { tipo: "entrega" }> }) {
  const { contenido } = comprobante;
  return (
    <ClayCard>
      <Encabezado comprobante={comprobante} />
      <ul className="mt-3">
        {contenido.prendas.map((prenda, i) => (
          <Prenda key={i} prenda={prenda} observaciones={prenda.observaciones} />
        ))}
      </ul>
      <dl className="mt-4 grid grid-cols-2 gap-4 border-t border-(--sw-hairline) pt-4 sm:grid-cols-3">
        <Dato etiqueta="Total" valor={formatCOP(contenido.total_servicio)} />
        <Dato etiqueta="Pagado" valor={formatCOP(contenido.total_pagado)} />
      </dl>
      <Pagos pagos={contenido.pagos} />
    </ClayCard>
  );
}

function UnComprobante({ comprobante }: { comprobante: Comprobante }) {
  return comprobante.tipo === "abono" ? (
    <ComprobanteDeAbono comprobante={comprobante} />
  ) : (
    <ComprobanteDeEntrega comprobante={comprobante} />
  );
}

/** Comprobantes digitales (HU22): uno por tipo (abono/entrega), inmutables desde que se generan. */
export default function Comprobantes({ comprobantes }: { comprobantes: Comprobante[] }) {
  if (comprobantes.length === 0) return null;
  return (
    <div className="mb-6 flex flex-col gap-4">
      <h2 className="text-lg font-bold text-(--sw-ink)">Comprobantes</h2>
      {comprobantes.map((comprobante) => (
        <UnComprobante key={comprobante.tipo} comprobante={comprobante} />
      ))}
    </div>
  );
}
