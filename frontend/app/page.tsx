import Link from "next/link";

import AgentPanel from "./AgentPanel";
import AiSection from "./AiSection";
import AnalyticsProvider from "./AnalyticsProvider";
import OpenIncident from "./OpenIncident";
import OpsDashboard from "./OpsDashboard";
import OutageControl from "./OutageControl";
import PaymentsList from "./PaymentsList";
import ProcessorHealthPanel from "./ProcessorHealthPanel";
import SimulatedRun from "./SimulatedRun";
import StoryMode from "./StoryMode";
import ValueStory, { ValueHeadline } from "./ValueStory";
import { REPLAY } from "./lib/replay/enabled";

// ADR-0018 order: the value story (problem, money saved), then the AI section, then the dense analyst console.
// The static replay (REL-78) leads with the simulated run instead (the answer, then a run-your-own panel), and the
// recorded story and console follow, each labelled recorded.
function ReplayHome() {
  return (
    <main className="replay-main">
      <SimulatedRun />
      <div className="sim-wrap sim-recorded" id="sim-recorded">
        <section aria-label="Recorded replay" className="sim-card sim-intro">
          <h2>The recorded outage story</h2>
          <p>
            Synthetic data only. Below is a pre-recorded run of Relay&apos;s outage story: the console, the operations
            dashboard and the AI agent&apos;s steps, played back from one recording. No backend, API key or model is
            running. This part is the recorded run; the part above is simulated in your browser.
          </p>
        </section>
        <OutageControl />
        <StoryMode />
        <AnalyticsProvider>
          <ValueStory />
          <AiSection />
        </AnalyticsProvider>
        <div id="console" tabIndex={-1} className="console">
          <div className="console-grid">
            <ProcessorHealthPanel />
            <OpenIncident />
          </div>
          <div className="console-grid">
            <OpsDashboard />
            <AgentPanel />
          </div>
          <PaymentsList />
        </div>
      </div>
    </main>
  );
}

export default function Home() {
  if (REPLAY) return <ReplayHome />;
  return (
    <main>
      <a className="skip" href="#console">
        Skip to the payments console
      </a>
      <AnalyticsProvider>
        <header className="top">
          <p className="top-eyebrow">Relay · payments console · synthetic data only</p>
          <ValueHeadline />
          <nav aria-label="Pages">
            <Link href="/incidents" prefetch={false}>
              Incidents
            </Link>{" "}
            <Link href="/analytics" prefetch={false}>
              Analytics
            </Link>
          </nav>
        </header>
        <OutageControl />
        <StoryMode />
        <ValueStory />
        <AiSection />
      </AnalyticsProvider>
      <div id="console" tabIndex={-1} className="console">
        <div className="console-grid">
          <ProcessorHealthPanel />
          <OpenIncident />
        </div>
        <div className="console-grid">
          <OpsDashboard />
          <AgentPanel />
        </div>
        <PaymentsList />
      </div>
    </main>
  );
}
