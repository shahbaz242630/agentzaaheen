// The judges' demo (ADR-SEC-025): the real dashboard, inside a demo bar, with the demo's own
// sign-in. Until the set-up is finished, the set-up stands where the app would.
import "./demo.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "../../../dashboard/src/App";
import { applyStoredTheme } from "../../../dashboard/src/theme";
import { keepAnswersInSight } from "./answersInSight";
import { DemoBar } from "./DemoBar";
import { Follow } from "./live";
import { Guide } from "./Guide";
import { watchSteps } from "./guideState";
import { ConfirmHost, installStandIn } from "./passkeyStandIn";
import { ReasonHost } from "./reason";
import { SetupGate } from "./SetupGate";
import { RoundStrip } from "./RoundStrip";

applyStoredTheme();
installStandIn();
watchSteps();
keepAnswersInSight();

const root = document.getElementById("root");
if (root === null) throw new Error("index.html has no #root element");

createRoot(root).render(
  <StrictMode>
    <div className="flex h-full flex-col">
      <DemoBar />
      <SetupGate>
        <Guide />
        <RoundStrip />
        <div className="min-h-0 flex-1 overflow-auto">
          <App />
        </div>
        <Follow />
      </SetupGate>
    </div>
    <ConfirmHost />
    <ReasonHost />
  </StrictMode>,
);
