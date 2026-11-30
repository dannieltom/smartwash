"use client";

import { useRouter } from "next/navigation";
import { Fragment, useState } from "react";

import { actualizarReglaInactividad, leerErroresApi, type ReglaInactividad } from "@/lib/api";
import { ClayBadge, ClayButton, ClayCard } from "../components/ui/clay";
import { BuscadorLocal, useFiltroLocal } from "../components/lista/filtro-local";
import ReglaInactividadForm from "./regla-inactividad-form";

export default function TablaReglasInactividad({ reglas: todas }: { reglas: ReglaInactividad[] }) {
  const router = useRouter();
  const { texto, setTexto, filtradas: reglas } = useFiltroLocal(todas, (regla) => [regla.nombre]);
  const [editandoId, setEditandoId] = useState<number | null>(null);
  const [ocupadoId, setOcupadoId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function alternarActiva(regla: ReglaInactividad) {
    setOcupadoId(regla.id);
    setError(null);
    const response = await actualizarReglaInactividad(regla.id, { activa: !regla.activa }).catch(() => null);
    setOcupadoId(null);

    if (response?.ok) {
      router.refresh();
      return;
    }
    const detalle = response ? Object.values(await leerErroresApi(response)).flat().join(" ") : "";
    setError(detalle || "No se pudo cambiar el estado de la regla.");
  }

  if (todas.length === 0) {
    return (
      <ClayCard>
        <p className="text-sm text-(--sw-ink-soft)">Todavia no hay reglas de inactividad.</p>
      </ClayCard>
    );
  }

  return (
    <>
      <BuscadorLocal etiqueta="Buscar reglas" texto={texto} onCambiar={setTexto} />
      {reglas.length === 0 && (
        <ClayCard className="mb-4">
          <p className="text-sm text-(--sw-ink-soft)">Ninguna regla coincide con la búsqueda.</p>
        </ClayCard>
      )}
      {error && (
        <p role="alert" className="mb-4 text-sm font-medium text-(--sw-danger)">
          {error}
        </p>
      )}
      <ClayCard className="overflow-x-auto p-0">
        <table className="sw-tabla w-full text-left text-sm">
          <thead>
            <tr className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">
              <th className="px-5 py-3">Regla</th>
              <th className="px-5 py-3">Dias sin compra</th>
              <th className="px-5 py-3">Puntos</th>
              <th className="px-5 py-3">Estado</th>
              <th className="px-5 py-3">
                <span className="sr-only">Acciones</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {reglas.map((regla) => (
              <Fragment key={regla.id}>
                <tr className="border-t border-(--sw-hairline)">
                  <td data-label="Regla" className="px-5 py-3 font-semibold text-(--sw-ink)">{regla.nombre}</td>
                  <td data-label="Dias sin compra" className="px-5 py-3 text-(--sw-ink-soft) tabular-nums">
                    {regla.dias_sin_compra}
                  </td>
                  <td data-label="Puntos" className="px-5 py-3 text-(--sw-ink-soft) tabular-nums">{regla.puntos}</td>
                  <td data-label="Estado" className="px-5 py-3">
                    <ClayBadge color={regla.activa ? "mint" : "peach"}>
                      {regla.activa ? "Activa" : "Inactiva"}
                    </ClayBadge>
                  </td>
                  <td className="px-5 py-3">
                    <div className="flex flex-wrap justify-end gap-2">
                      <ClayButton
                        type="button"
                        variant="secundario"
                        disabled={editandoId === regla.id}
                        onClick={() => setEditandoId(regla.id)}
                      >
                        Editar
                      </ClayButton>
                      <ClayButton
                        type="button"
                        variant="secundario"
                        disabled={ocupadoId === regla.id}
                        onClick={() => alternarActiva(regla)}
                      >
                        {ocupadoId === regla.id ? "..." : regla.activa ? "Desactivar" : "Activar"}
                      </ClayButton>
                    </div>
                  </td>
                </tr>
                {editandoId === regla.id && (
                  <tr className="bg-(--sw-bg-deep)/30">
                    <td colSpan={5} className="px-5 py-4">
                      <ReglaInactividadForm regla={regla} onTerminar={() => setEditandoId(null)} />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </ClayCard>
    </>
  );
}
