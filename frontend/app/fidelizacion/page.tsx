import { cookies } from "next/headers";
import Link from "next/link";
import { redirect } from "next/navigation";

import { getCurrentUser, getReglasDescuento, getReglasInactividad } from "@/lib/api";
import { ClayCard, Encabezado } from "../components/ui/clay";
import ClientesInactivos from "./clientes-inactivos";
import EnviarComunicaciones from "./enviar-comunicaciones";
import ReglaDescuentoForm from "./regla-form";
import ReglaInactividadForm from "./regla-inactividad-form";
import TablaReglas from "./tabla-reglas";
import TablaReglasInactividad from "./tabla-reglas-inactividad";

export default async function FidelizacionPage() {
  const cookieStore = await cookies();
  const user = await getCurrentUser(cookieStore);
  if (!user) redirect("/login");
  if (user.rol !== "administrador") redirect("/");

  const [reglas, reglasInactividad] = await Promise.all([
    getReglasDescuento(cookieStore),
    getReglasInactividad(cookieStore),
  ]);

  return (
    <main className="mx-auto max-w-5xl px-4 py-8 sm:px-8 sm:py-12">
      <Encabezado eyebrow="Administracion · EP08" titulo="Fidelizacion">
        Configura reglas de descuento para tus clientes (HU08).{" "}
        <Link href="/fidelizacion/promociones" className="font-bold underline">
          Ver promociones
        </Link>
      </Encabezado>

      <ClayCard className="mb-6">
        <h2 className="sw-eyebrow">Comunicaciones a clientes</h2>
        <EnviarComunicaciones className="mt-4" />
      </ClayCard>

      <ClayCard className="mb-6">
        <h2 className="sw-eyebrow">Nueva regla de descuento</h2>
        <ReglaDescuentoForm className="mt-4" />
      </ClayCard>

      {reglas === null ? (
        <ClayCard>
          <p className="text-sm text-(--sw-ink-soft)">
            No se pudieron cargar las reglas. Verifica que el backend este en ejecucion.
          </p>
        </ClayCard>
      ) : (
        <TablaReglas reglas={reglas} />
      )}

      <h2 className="mt-10 mb-3 sw-eyebrow">Clientes inactivos</h2>

      <ClayCard className="mb-6">
        <h2 className="sw-eyebrow">Nueva regla de inactividad</h2>
        <ReglaInactividadForm className="mt-4" />
      </ClayCard>

      {reglasInactividad === null ? (
        <ClayCard className="mb-6">
          <p className="text-sm text-(--sw-ink-soft)">
            No se pudieron cargar las reglas de inactividad. Verifica que el backend este en ejecucion.
          </p>
        </ClayCard>
      ) : (
        <div className="mb-6">
          <TablaReglasInactividad reglas={reglasInactividad} />
        </div>
      )}

      <ClayCard>
        <ClientesInactivos />
      </ClayCard>
    </main>
  );
}
