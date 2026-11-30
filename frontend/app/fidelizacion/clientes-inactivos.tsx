"use client";

import { useEffect, useState } from "react";

import {
  asignarBeneficiosInactividad,
  getClientesInactivos,
  leerErroresApi,
  type ClienteInactivo,
  type ResultadoAsignacionInactividad,
} from "@/lib/api";
import { formatFecha } from "@/lib/format";
import { ClayBadge, ClayButton, ClayCard } from "../components/ui/clay";

type Lista = ClienteInactivo[] | "cargando" | "error" | "sin-reglas";

async function cargar(): Promise<Lista> {
  const response = await getClientesInactivos().catch(() => null);
  if (!response) return "error";
  if (response.status === 409) return "sin-reglas";
  if (!response.ok) return "error";
  return (await response.json()) as ClienteInactivo[];
}

export default function ClientesInactivos() {
  const [lista, setLista] = useState<Lista>("cargando");
  const [asignando, setAsignando] = useState(false);
  const [resultado, setResultado] = useState<ResultadoAsignacionInactividad | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    cargar().then(setLista);
  }, []);

  async function asignar() {
    setAsignando(true);
    setError(null);
    setResultado(null);
    const response = await asignarBeneficiosInactividad().catch(() => null);
    setAsignando(false);

    if (!response) {
      setError("No se pudo conectar con el servidor. Intenta de nuevo.");
      return;
    }
    if (response.status === 409) {
      setError("Configura al menos una regla de inactividad activa.");
      return;
    }
    if (!response.ok) {
      const { detail } = await leerErroresApi(response);
      setError(detail?.[0] ?? `No se pudo completar el proceso (error ${response.status}).`);
      return;
    }
    setResultado((await response.json()) as ResultadoAsignacionInactividad);
    setLista(await cargar());
  }

  return (
    <div>
      <p className="text-sm text-(--sw-ink-soft)">
        Clientes que llevan sin comprar el periodo de alguna regla de inactividad activa. Al asignar
        beneficios, cada cliente recibe los puntos de todas las reglas que ya cumple y no se le pagan
        dos veces por el mismo periodo.
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <ClayButton type="button" onClick={asignar} disabled={asignando}>
          {asignando ? "Asignando..." : "Asignar beneficios"}
        </ClayButton>
      </div>

      {error && (
        <div role="alert" className="clay-sm mt-4 border-l-8 border-l-(--sw-coral) p-4 text-sm">
          <p className="font-semibold text-(--sw-ink)">No se asignaron beneficios</p>
          <p className="mt-1 text-(--sw-ink-soft)">{error}</p>
        </div>
      )}

      {resultado && (
        <p role="status" className="clay-sm mt-4 border-l-8 border-l-(--sw-mint) p-3 text-sm font-semibold text-(--sw-ink)">
          Se asignaron {resultado.puntos} puntos en {resultado.beneficios} beneficios a {resultado.clientes}{" "}
          clientes.
        </p>
      )}

      <div className="mt-4">
        {lista === "cargando" && <p className="text-sm text-(--sw-ink-soft)">Cargando clientes inactivos...</p>}
        {lista === "error" && (
          <p className="text-sm text-(--sw-ink-soft)">No se pudo cargar la lista. Intenta de nuevo.</p>
        )}
        {lista === "sin-reglas" && (
          <p className="text-sm text-(--sw-ink-soft)">
            Configura al menos una regla de inactividad activa para ver quien esta inactivo.
          </p>
        )}
        {Array.isArray(lista) && lista.length === 0 && (
          <p className="text-sm text-(--sw-ink-soft)">Ningun cliente esta inactivo por ahora.</p>
        )}
        {Array.isArray(lista) && lista.length > 0 && (
          <ClayCard className="overflow-x-auto p-0">
            <table className="sw-tabla w-full text-left text-sm">
              <thead>
                <tr className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">
                  <th className="px-5 py-3">Cliente</th>
                  <th className="px-5 py-3">Clasificacion</th>
                  <th className="px-5 py-3">Puntos</th>
                  <th className="px-5 py-3">Ultima compra</th>
                  <th className="px-5 py-3">Dias inactivo</th>
                </tr>
              </thead>
              <tbody>
                {lista.map((cliente) => (
                  <tr key={cliente.id} className="border-t border-(--sw-hairline)">
                    <td data-label="Cliente" className="px-5 py-3 font-semibold text-(--sw-ink)">
                      {cliente.nombre_completo}
                      <span className="block text-xs font-normal text-(--sw-ink-soft)">{cliente.documento}</span>
                    </td>
                    <td data-label="Clasificacion" className="px-5 py-3">
                      <ClayBadge>{cliente.clasificacion}</ClayBadge>
                    </td>
                    <td data-label="Puntos" className="px-5 py-3 text-(--sw-ink-soft) tabular-nums">
                      {cliente.puntos}
                    </td>
                    <td data-label="Ultima compra" className="px-5 py-3 text-(--sw-ink-soft)">
                      {formatFecha(cliente.ultima_actividad)}
                    </td>
                    <td data-label="Dias inactivo" className="px-5 py-3 text-(--sw-ink-soft) tabular-nums">
                      {cliente.dias_inactivo}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ClayCard>
        )}
      </div>
    </div>
  );
}
