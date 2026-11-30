"use client";

import { useState, type FormEvent } from "react";

import { AlertaErrores } from "@/app/catalogo/errores";
import { consultarMisPuntos, leerErroresApi, type MisPuntos } from "@/lib/api";
import { formatCOP } from "@/lib/format";
import { ClayBadge, ClayButton, ClayCard, ClayField, ClayInput } from "../components/ui/clay";

type Fallo = { titulo: string; mensaje: string };

function Beneficios({ beneficios }: { beneficios: MisPuntos["beneficios"] }) {
  if (beneficios.length === 0) return null;
  return (
    <div className="mt-4">
      <h3 className="sw-eyebrow">Beneficios disponibles</h3>
      <ul className="mt-2 flex flex-col gap-3">
        {beneficios.map((beneficio) => (
          <li key={beneficio.nombre} className="clay-sm p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-semibold text-(--sw-ink)">{beneficio.nombre}</p>
              <ClayBadge color="mint">
                {beneficio.tipo === "porcentaje" ? `${beneficio.valor}%` : formatCOP(beneficio.valor)}
              </ClayBadge>
            </div>
            {beneficio.descripcion && (
              <p className="mt-1 text-sm text-(--sw-ink-soft)">{beneficio.descripcion}</p>
            )}
            <p className="mt-1 text-xs text-(--sw-ink-soft)">Vigente hasta {beneficio.vigente_hasta}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function ConsultaPuntos() {
  const [resultado, setResultado] = useState<MisPuntos | null>(null);
  const [fallo, setFallo] = useState<Fallo | null>(null);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const documento = String(form.get("documento") ?? "").trim();
    const correo = String(form.get("correo") ?? "").trim();
    if (!documento || !correo) return;
    setPending(true);
    setFallo(null);
    setResultado(null);

    const response = await consultarMisPuntos(documento, correo).catch(() => null);
    setPending(false);

    if (response?.ok) {
      setResultado((await response.json()) as MisPuntos);
    } else if (response?.status === 404) {
      const { detail } = await leerErroresApi(response);
      setFallo({
        titulo: "No encontramos tus datos",
        mensaje: detail?.[0] ?? "No hay información disponible con esos datos. Revisa tu cédula y el correo que registraste.",
      });
    } else if (response?.status === 429) {
      setFallo({ titulo: "Demasiados intentos", mensaje: "Demasiados intentos. Inténtalo de nuevo más tarde." });
    } else if (response?.status === 400) {
      const errores = await leerErroresApi(response);
      setFallo({ titulo: "Revisa los datos", mensaje: Object.values(errores).flat()[0] ?? "Revisa tu cédula y tu correo." });
    } else {
      setFallo({
        titulo: "No se pudo consultar",
        mensaje: "No pudimos consultar tus puntos en este momento. Intenta de nuevo en unos minutos.",
      });
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <form onSubmit={onSubmit} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <ClayField label="Cédula">
          <ClayInput name="documento" inputMode="numeric" autoComplete="off" required />
        </ClayField>
        <ClayField label="Correo electrónico (el que registraste con nosotros)">
          <ClayInput name="correo" type="email" autoComplete="email" required />
        </ClayField>
        <div className="sm:col-span-2">
          <ClayButton type="submit" disabled={pending}>
            {pending ? "Consultando..." : "Consultar"}
          </ClayButton>
        </div>
      </form>

      {fallo && <AlertaErrores titulo={fallo.titulo} errores={[fallo.mensaje]} />}

      {resultado && (
        <ClayCard>
          <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <dt className="text-xs font-semibold tracking-wide text-(--sw-ink-soft) uppercase">
                Puntos disponibles
              </dt>
              <dd className="mt-1 text-2xl font-black text-(--sw-ink) tabular-nums">{resultado.puntos}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold tracking-wide text-(--sw-ink-soft) uppercase">
                Equivalen a
              </dt>
              <dd className="mt-1 text-2xl font-black text-(--sw-ink) tabular-nums">
                {formatCOP(resultado.valor_puntos)}
              </dd>
            </div>
          </dl>
          {resultado.mensaje && (
            <p role="status" className="clay-sm mt-4 border-l-8 border-l-(--sw-accent) p-3 text-sm font-semibold text-(--sw-ink)">
              {resultado.mensaje}
            </p>
          )}
          <Beneficios beneficios={resultado.beneficios} />
        </ClayCard>
      )}
    </div>
  );
}
