import Link from "next/link";

import IncidentDetail from "../../IncidentDetail";
import { replayIds } from "../../lib/replay/params";

export const metadata = { title: "Incident detail" };

// The static replay build pre-renders the ids in the recording; the live console renders on demand.
export const generateStaticParams = () => replayIds("incidents");

export default async function IncidentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <main>
      <header>
        <h1>Relay</h1>
        <p>
          <Link href="/incidents" prefetch={false}>
            All incidents
          </Link>
        </p>
      </header>
      <IncidentDetail id={id} />
    </main>
  );
}
