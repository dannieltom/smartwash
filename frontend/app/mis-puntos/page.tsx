import { ClayCard, Encabezado } from "../components/ui/clay";
import ConsultaPuntos from "./consulta-puntos";

export default function MisPuntosPage() {
  return (
    <main className="mx-auto max-w-2xl px-4 py-8 sm:px-8 sm:py-12">
      <Encabezado eyebrow="Fidelizacion" titulo="Mis puntos y beneficios">
        Consulta tus puntos acumulados y los beneficios disponibles con tu cédula y el correo que
        registraste. No necesitas una cuenta.
      </Encabezado>

      <ClayCard>
        <ConsultaPuntos />
      </ClayCard>
    </main>
  );
}
