import Link from "next/link";

import AnalyticsView from "../AnalyticsView";

export const metadata = { title: "Analytics" };

export default function AnalyticsPage() {
  return (
    <main>
      <header>
        <h1>Relay</h1>
        <p>
          <Link href="/">All payments</Link>{" "}
          <Link href="/incidents" prefetch={false}>
            Incidents
          </Link>
        </p>
      </header>
      <AnalyticsView />
    </main>
  );
}
