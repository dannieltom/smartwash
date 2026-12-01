"use client";

import { useEffect, useState } from "react";

export type Datos<T> = T | "cargando" | "error" | null;

export async function leer<T>(promesa: Promise<Response>): Promise<Datos<T>> {
  const response = await promesa.catch(() => null);
  if (!response) return "error";
  if (!response.ok) return "error";
  return (await response.json().catch(() => null)) as T | null;
}

/** Carga datos identificados por `clave` (p. ej. el periodo pedido): si `clave` cambia antes de
 * que la respuesta llegue, esa respuesta vieja se descarta. Mientras tanto se ve "cargando", nunca
 * el dato de la clave anterior. El setState vive en el `.then`, nunca de forma sincrona en el efecto. */
export function useCargaPorClave<T>(clave: string, cargar: () => Promise<Datos<T>>): Datos<T> {
  const [cargado, setCargado] = useState<{ datos: Datos<T>; clave: string }>({
    datos: "cargando",
    clave: "",
  });

  useEffect(() => {
    let cancelado = false;
    cargar().then((datos) => {
      if (!cancelado) setCargado({ datos, clave });
    });
    return () => {
      cancelado = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `cargar` se recrea cada render; `clave` ya identifica la peticion
  }, [clave]);

  return cargado.clave === clave ? cargado.datos : "cargando";
}

export function CargandoOError({ datos }: { datos: "cargando" | "error" | null }) {
  if (datos === "cargando") return <p className="text-sm text-(--sw-ink-soft)">Cargando...</p>;
  return <p className="text-sm text-(--sw-ink-soft)">No se pudo cargar este indicador.</p>;
}
