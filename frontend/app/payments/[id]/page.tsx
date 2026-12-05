import Link from "next/link";

import PaymentDetail from "../../PaymentDetail";
import { replayIds } from "../../lib/replay/params";

export const metadata = { title: "Payment detail" };

// The static replay build pre-renders the ids in the recording; the live console renders on demand.
export const generateStaticParams = () => replayIds("payments");

export default async function PaymentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <main>
      <header>
        <h1>Relay</h1>
        <p>
          <Link href="/">All payments</Link>
        </p>
      </header>
      <PaymentDetail id={id} />
    </main>
  );
}
