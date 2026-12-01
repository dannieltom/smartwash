"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FocusEvent, type PointerEvent, type ReactNode } from "react";

export type Barra = {
  clave: string;
  etiqueta: string;
  valor: number;
  detalle: string;
  href?: string;
  corta?: string;
};

export type Parte = { clave: string; etiqueta: string; valor: number; color: string; detalle?: string };

type Punta = {
  x: number;
  y: number;
  ancho: number;
  titulo: string;
  detalle: string;
};

function useMontado() {
  const [montado, setMontado] = useState(false);
  useEffect(() => {
    const cuadro = requestAnimationFrame(() => setMontado(true));
    return () => cancelAnimationFrame(cuadro);
  }, []);
  return montado;
}

function usePunta() {
  const contenedor = useRef<HTMLDivElement>(null);
  const [punta, setPunta] = useState<Punta | null>(null);

  function desde(evento: PointerEvent | FocusEvent, titulo: string, detalle: string) {
    const caja = contenedor.current?.getBoundingClientRect();
    if (!caja) return;
    if ("clientX" in evento) {
      setPunta({
        x: evento.clientX - caja.left,
        y: evento.clientY - caja.top,
        ancho: caja.width,
        titulo,
        detalle,
      });
      return;
    }
    const marca = evento.currentTarget.getBoundingClientRect();
    setPunta({
      x: marca.left + marca.width / 2 - caja.left,
      y: marca.top - caja.top,
      ancho: caja.width,
      titulo,
      detalle,
    });
  }

  return { contenedor, punta, desde, quitar: () => setPunta(null) };
}

function Globo({ punta }: { punta: Punta | null }) {
  if (!punta) return null;
  const alBorde = punta.x > punta.ancho - 150;
  return (
    <div
      role="presentation"
      className="pointer-events-none absolute z-10 rounded-lg border border-(--sw-hairline) bg-(--sw-surface) px-3 py-2 text-xs shadow-lg"
      style={{
        left: punta.x,
        top: punta.y,
        transform: `translate(${alBorde ? "calc(-100% - 12px)" : "12px"}, calc(-100% - 8px))`,
      }}
    >
      <p className="text-sm font-bold text-(--sw-ink) tabular-nums">{punta.detalle}</p>
      <p className="text-(--sw-ink-soft)">{punta.titulo}</p>
    </div>
  );
}

function abreviar(valor: number) {
  if (valor >= 1_000_000) return `${+(valor / 1_000_000).toFixed(1)} M`;
  if (valor >= 1_000) return `${+(valor / 1_000).toFixed(1)} K`;
  return String(valor);
}

export function BarrasVerticales({
  datos,
  descripcion,
  formatoEje = abreviar,
}: {
  datos: Barra[];
  descripcion: string;
  formatoEje?: (valor: number) => string;
}) {
  const montado = useMontado();
  const { contenedor, punta, desde, quitar } = usePunta();
  const maximo = Math.max(...datos.map((d) => d.valor), 1);

  return (
    <figure className="m-0">
      <div ref={contenedor} className="relative" role="group" aria-label={descripcion}>
        <div className="flex gap-3">
          <div className="flex h-44 shrink-0 flex-col justify-between pb-px text-[11px] text-(--sw-ink-soft) tabular-nums">
            <span>{formatoEje(maximo)}</span>
            <span>0</span>
          </div>
          <div className="flex flex-1 justify-around gap-0.5">
            {datos.map((d) => (
              <div
                key={d.clave}
                tabIndex={0}
                aria-label={`${d.etiqueta}: ${d.detalle}`}
                className="group flex max-w-8 min-w-0.5 flex-1 flex-col items-center outline-none"
                onPointerMove={(e) => desde(e, d.etiqueta, d.detalle)}
                onPointerLeave={quitar}
                onFocus={(e) => desde(e, d.etiqueta, d.detalle)}
                onBlur={quitar}
              >
                <div className="flex h-44 w-full items-end justify-center border-b border-(--sw-hairline)">
                  <div
                    className="w-full max-w-6 rounded-t-[4px] bg-(--sw-viz-1) transition-[height,filter] duration-700 ease-out group-hover:brightness-125 group-focus-visible:brightness-125 motion-reduce:transition-none"
                    style={{
                      height: montado ? `${Math.max((d.valor / maximo) * 100, d.valor > 0 ? 2 : 0)}%` : "0%",
                    }}
                  />
                </div>
                <span className="mt-1 h-4 text-[10px] whitespace-nowrap text-(--sw-ink-soft)">{d.corta ?? ""}</span>
              </div>
            ))}
          </div>
        </div>
        <Globo punta={punta} />
      </div>
    </figure>
  );
}

export function BarrasHorizontales({
  datos,
  descripcion,
  color = "var(--sw-viz-1)",
  nombre,
  numerar = false,
  elegida = null,
  onElegir,
}: {
  datos: Barra[];
  descripcion: string;
  color?: string;
  nombre?: (barra: Barra) => ReactNode;
  numerar?: boolean;
  elegida?: string | null;
  onElegir?: (clave: string) => void;
}) {
  const montado = useMontado();
  const { contenedor, punta, desde, quitar } = usePunta();
  const maximo = Math.max(...datos.map((d) => d.valor), 1);

  return (
    <div ref={contenedor} className="relative" role="group" aria-label={descripcion}>
      <ul className="m-0 flex list-none flex-col gap-1 p-0">
        {datos.map((d, i) => {
          const contenido = (
            <>
              <div className="flex items-baseline justify-between gap-3 text-sm">
                <span className="flex min-w-0 items-baseline gap-2 text-(--sw-ink)">
                  {numerar && (
                    <span className="w-5 shrink-0 text-right font-bold text-(--sw-ink-soft) tabular-nums">
                      {i + 1}.
                    </span>
                  )}
                  <span className="truncate">{nombre ? nombre(d) : d.etiqueta}</span>
                </span>
                <span className="shrink-0 font-semibold text-(--sw-ink) tabular-nums">{d.detalle}</span>
              </div>
              <div className="mt-1 h-2 rounded-full bg-(--sw-hairline)">
                <div
                  className="h-2 rounded-full transition-[width,filter] duration-700 ease-out group-hover:brightness-125 group-focus-visible:brightness-125 motion-reduce:transition-none"
                  style={{
                    width: montado ? `${Math.max((d.valor / maximo) * 100, d.valor > 0 ? 2 : 0)}%` : "0%",
                    background: color,
                  }}
                />
              </div>
            </>
          );
          const comun = {
            "aria-label": `${d.etiqueta}: ${d.detalle}`,
            onPointerMove: (e: PointerEvent) => desde(e, d.etiqueta, d.detalle),
            onPointerLeave: quitar,
            onFocus: (e: FocusEvent) => desde(e, d.etiqueta, d.detalle),
            onBlur: quitar,
          };
          return (
            <li key={d.clave}>
              {onElegir ? (
                <button
                  type="button"
                  {...comun}
                  aria-pressed={elegida === d.clave}
                  onClick={() => onElegir(d.clave)}
                  className={`group block w-full cursor-pointer rounded-lg px-2 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-(--sw-viz-1) ${
                    elegida === d.clave ? "bg-(--sw-guias) ring-1 ring-(--sw-hairline)" : "hover:bg-(--sw-guias)"
                  }`}
                >
                  {contenido}
                </button>
              ) : (
                <div {...comun} tabIndex={0} className="group block rounded-lg px-2 py-1.5 outline-none">
                  {contenido}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <Globo punta={punta} />
    </div>
  );
}

export function EnlaceBarra({ href, children }: { href?: string; children: ReactNode }) {
  if (!href) return <>{children}</>;
  return (
    <Link href={href} className="underline">
      {children}
    </Link>
  );
}

const RADIO = 42;
const CIRCUNFERENCIA = 2 * Math.PI * RADIO;
const HUECO = 2;

export function Dona({
  partes,
  descripcion,
  centro,
  elegida = null,
  onElegir,
  sinLeyenda = false,
}: {
  partes: Parte[];
  descripcion: string;
  centro: { valor: string; etiqueta: string };
  elegida?: string | null;
  onElegir?: (clave: string) => void;
  sinLeyenda?: boolean;
}) {
  const montado = useMontado();
  const { contenedor, punta, desde, quitar } = usePunta();
  const total = partes.reduce((suma, p) => suma + p.valor, 0);
  const visibles = partes.filter((p) => p.valor > 0);
  const porcentajeDe = (valor: number) => (total > 0 ? Math.round((valor / total) * 100) : 0);

  return (
    <div className="flex flex-wrap items-center gap-6">
      <div ref={contenedor} className="relative size-44 shrink-0" role="group" aria-label={descripcion}>
        <svg viewBox="0 0 100 100" className="size-full -rotate-90" aria-hidden={visibles.length === 0}>
          <circle cx="50" cy="50" r={RADIO} fill="none" stroke="var(--sw-hairline)" strokeWidth="10" />
          {visibles.map((p, i) => {
            const largo = (p.valor / total) * CIRCUNFERENCIA;
            const inicio =
              (visibles.slice(0, i).reduce((suma, anterior) => suma + anterior.valor, 0) / total) * CIRCUNFERENCIA;
            const dibujado = montado ? Math.max(largo - (visibles.length > 1 ? HUECO : 0), 0.5) : 0;
            const texto = p.detalle ?? `${p.valor} · ${porcentajeDe(p.valor)}%`;
            return (
              <circle
                key={p.clave}
                cx="50"
                cy="50"
                r={RADIO}
                fill="none"
                stroke={p.color}
                strokeWidth={elegida === p.clave ? 13 : 10}
                strokeDasharray={`${dibujado} ${CIRCUNFERENCIA}`}
                strokeDashoffset={-inicio}
                tabIndex={0}
                aria-label={`${p.etiqueta}: ${texto}`}
                className={`transition-[stroke-dasharray,stroke-width,filter] duration-1000 ease-out outline-none hover:brightness-125 focus-visible:brightness-125 motion-reduce:transition-none ${
                  onElegir ? "cursor-pointer" : "cursor-default"
                }`}
                onClick={onElegir ? () => onElegir(p.clave) : undefined}
                onPointerMove={(e) => desde(e, p.etiqueta, texto)}
                onPointerLeave={quitar}
                onFocus={(e) => desde(e, p.etiqueta, texto)}
                onBlur={quitar}
              />
            );
          })}
        </svg>
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-3xl font-black text-(--sw-ink) tabular-nums">{centro.valor}</span>
          <span className="text-xs text-(--sw-ink-soft)">{centro.etiqueta}</span>
        </div>
        <Globo punta={punta} />
      </div>
      {!sinLeyenda && (
        <ul className="m-0 flex min-w-40 flex-1 list-none flex-col gap-1 p-0 text-sm">
          {partes.map((p) => {
            const fila = (
              <>
                <span className="size-3 shrink-0 rounded-sm" style={{ background: p.color }} aria-hidden />
                <span className="text-left text-(--sw-ink)">{p.etiqueta}</span>
                <span className="ml-auto pl-4 text-right font-semibold text-(--sw-ink) tabular-nums">
                  {p.detalle ?? p.valor}
                  {total > 0 && <span className="ml-1 font-normal text-(--sw-ink-soft)">{porcentajeDe(p.valor)}%</span>}
                </span>
              </>
            );
            return (
              <li key={p.clave}>
                {onElegir ? (
                  <button
                    type="button"
                    aria-pressed={elegida === p.clave}
                    onClick={() => onElegir(p.clave)}
                    className={`flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 outline-none focus-visible:ring-2 focus-visible:ring-(--sw-viz-1) ${
                      elegida === p.clave ? "bg-(--sw-guias) ring-1 ring-(--sw-hairline)" : "hover:bg-(--sw-guias)"
                    }`}
                  >
                    {fila}
                  </button>
                ) : (
                  <div className="flex items-center gap-2 px-2 py-1.5">{fila}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
