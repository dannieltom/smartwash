import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { getCurrentUser } from "@/lib/api";
import { Encabezado } from "../components/ui/clay";
import IndicadoresDashboard from "./dashboard";

export default async function IndicadoresPage() {
  const cookieStore = await cookies();
  const user = await getCurrentUser(cookieStore);
  if (!user) redirect("/login");
  if (user.rol === "operario") redirect("/");

  return (
    <main className="mx-auto max-w-5xl px-4 py-8 sm:px-8 sm:py-12">
      <Encabezado eyebrow="Administracion · EP10" titulo="Indicadores">
        Ventas, servicios, clientes frecuentes, ordenes por estado y fidelizacion.
      </Encabezado>
      <IndicadoresDashboard rol={user.rol} />
    </main>
  );
}
