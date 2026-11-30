"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { actualizarReglaInactividad, crearReglaInactividad, leerErroresApi, type ReglaInactividad } from "@/lib/api";
import { cx } from "@/lib/cx";
import { ClayButton, ClayField, ClayInput } from "../components/ui/clay";

const ETIQUETAS: Record<string, string> = {
  nombre: "Nombre",
  dias_sin_compra: "Dias sin compra",
  puntos: "Puntos",
};

export default function ReglaInactividadForm({
  regla,
  onTerminar,
  className,
}: {
  regla?: ReglaInactividad;
  onTerminar?: () => void;
  className?: string;
}) {
  const router = useRouter();
  const [errores, setErrores] = useState<string[]>([]);
  const [guardada, setGuardada] = useState(false);
  const [pending, setPending] = useState(false);
  const editando = regla !== undefined;
  const accion = editando ? "actualizar" : "crear";

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formulario = event.currentTarget;
    setPending(true);
    setErrores([]);
    setGuardada(false);

    const form = new FormData(formulario);
    const datos: Omit<ReglaInactividad, "id"> = {
      nombre: String(form.get("nombre") ?? ""),
      dias_sin_compra: Number(form.get("dias_sin_compra") ?? 0),
      puntos: Number(form.get("puntos") ?? 0),
      activa: form.get("activa") === "on",
    };

    const response = await (regla ? actualizarReglaInactividad(regla.id, datos) : crearReglaInactividad(datos)).catch(
      () => null,
    );
    setPending(false);

    if (response?.ok) {
      if (editando) {
        onTerminar?.();
      } else {
        formulario.reset();
        setGuardada(true);
      }
      router.refresh();
      return;
    }

    if (!response) {
      setErrores(["No se pudo conectar con el servidor. Intenta de nuevo."]);
      return;
    }
    const mensajes = Object.entries(await leerErroresApi(response)).flatMap(([campo, lista]) =>
      lista.map((mensaje) => (ETIQUETAS[campo] ? `${ETIQUETAS[campo]}: ${mensaje}` : mensaje)),
    );
    setErrores(mensajes.length ? mensajes : [`No se pudo ${accion} la regla (error ${response.status}).`]);
  }

  return (
    <form onSubmit={onSubmit} className={cx("grid grid-cols-1 gap-4 sm:grid-cols-3", className)}>
      <ClayField label="Nombre de la regla">
        <ClayInput name="nombre" defaultValue={regla?.nombre} placeholder="Un mes sin comprar" required />
      </ClayField>
      <ClayField label="Dias sin compra">
        <ClayInput name="dias_sin_compra" type="number" min="1" defaultValue={regla?.dias_sin_compra} required />
      </ClayField>
      <ClayField label="Puntos a otorgar">
        <ClayInput name="puntos" type="number" min="1" defaultValue={regla?.puntos} required />
      </ClayField>
      <label className="flex min-h-11 items-center gap-2 text-sm font-bold text-(--sw-ink-soft) accent-(--sw-accent) sm:col-span-3">
        <input name="activa" type="checkbox" defaultChecked={regla?.activa ?? true} className="size-4" />
        {editando ? "Activa" : "Activa desde que se crea"}
      </label>

      <div className="flex flex-wrap items-center gap-3 sm:col-span-3">
        <ClayButton type="submit" disabled={pending}>
          {pending ? "Guardando..." : editando ? "Guardar cambios" : "Crear regla"}
        </ClayButton>
        {editando && (
          <ClayButton type="button" variant="secundario" onClick={onTerminar} disabled={pending}>
            Cancelar
          </ClayButton>
        )}
        {guardada && (
          <p role="status" className="text-sm text-(--sw-ink-soft)">
            Regla creada.
          </p>
        )}
      </div>

      {errores.length > 0 && (
        <div role="alert" className="clay-sm border-l-8 border-l-(--sw-coral) p-4 text-sm sm:col-span-3">
          <p className="font-semibold text-(--sw-ink)">No se pudo {accion} la regla</p>
          <ul className="mt-1 list-inside list-disc text-(--sw-ink-soft)">
            {errores.map((mensaje) => (
              <li key={mensaje}>{mensaje}</li>
            ))}
          </ul>
        </div>
      )}
    </form>
  );
}
