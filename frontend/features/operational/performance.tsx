"use client";
/** The model against the observations, week by week since the archive began (June 2026):
 * the rainfall itself, and each layer's error, bias and pattern correlation, as time series. */
import { PageBanner } from "@/components/ui";
import { ForecastVsObserved } from "@/features/operational/skill";

export default function Performance() {
  return (
    <div className="page">
      <div className="wrap">
        <PageBanner
          title="Model performance since June"
          crumbs={[
            { label: "Verification", href: "/verification" },
            { label: "Performance since June" },
          ]}
          subtitle="Each Sunday's Week-2 forecast since June 2026 against what CHIRPS, ARC 2.0, RFE 2.0 and GPM IMERG measured, week by week."
        />
        <ForecastVsObserved />
      </div>
    </div>
  );
}
