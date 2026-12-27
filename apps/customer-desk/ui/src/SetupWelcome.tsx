// The first thing a judge sees: what this is, one button, and beside it the agents at work.
import { ArrowRight } from "lucide-react";
import { useEffect, useRef } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { ThemeToggle } from "../../../dashboard/src/components/ui/ThemeToggle";
import { WelcomeShow } from "./WelcomeShow";

export function Welcome({ onStart }: { onStart: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <main className="w-page">
      <section className="w-left">
        <div className="w-logo">
          <BrandMark />
          Agent Zaaheen
          <ThemeToggle compact />
        </div>
        <div className="w-say">
          <h1 ref={heading} tabIndex={-1}>
            The AI agent for your whole business
          </h1>
          <p>
            Connect your app, SaaS or website. Zaaheen takes care of emails, code monitoring, analytics, marketing,
            payments and subscriptions, 24/7.
          </p>
          <p>Nothing goes out without your approval.</p>
          <div className="w-acts">
            <button type="button" className="w-go" onClick={onStart}>
              Start set-up
              <ArrowRight aria-hidden="true" />
            </button>
          </div>
        </div>
      </section>
      <section className="w-right" aria-label="What the agents do, with made-up examples">
        <WelcomeShow />
      </section>
    </main>
  );
}
