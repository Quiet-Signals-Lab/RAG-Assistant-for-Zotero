import React, { useEffect, useState } from "react";
import { startBuild, type BuildStatus } from "../../api/graph";
import { useSettings } from "../../contexts/SettingsContext";
import type { DeskModel } from "../../types/desk";
import { useDesk } from "../desk/DeskContext";
import { MODEL_STEPS, modelLine, modelRow } from "./aspects";
import { stepLine } from "./logic";

/** One model step in Library's Connections list. Only the reader's "Start" begins it; the section's Pause stops it. */
const ModelStepRow: React.FC<{
  step: (typeof MODEL_STEPS)[number];
  status: BuildStatus;
  model: DeskModel | null;
  onStarted: () => void;
  children?: React.ReactNode;
}> = ({ step, status, model, onStarted, children }) => {
  const { settings } = useSettings();
  const desk = useDesk();
  const [notice, setNotice] = useState("");
  const [starting, setStarting] = useState(false);
  const progress = status.steps[step.key];
  const started = !!status.started?.includes(step.key);
  const active = status.running && started;
  const line = stepLine(progress, active);
  const row = modelRow(status.running, started, line.state === "done", status.model_problem);
  const startedNotice = `${step.label} started.`;

  // "… started." is no longer true once the step has stopped
  useEffect(() => {
    if (!active) setNotice((n) => (n === startedNotice ? "" : n));
  }, [active, startedNotice]);

  async function start() {
    if (starting) return;
    setStarting(true);
    setNotice("");
    try {
      await startBuild({ steps: [step.key], cloud: settings.graphCloud === true });
      setNotice(startedNotice);
      onStarted();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "It did not start."); // 409 carries the backend's own reason
    }
    setStarting(false);
  }

  return (
    <li>
      {step.label} · <span className={line.state === "done" ? "build-step__state--done" : undefined}>{line.text}</span>
      <div className="build-step__meta">
        {row.meta === "model" && model?.model ? (
          modelLine(model.model, !model.cloud, !!model.measured?.results?.[step.job], active ? progress?.eta_seconds : null)
        ) : row.meta === "choose" ? (
          <>
            Needs a language model.{" "}
            <button type="button" className="link-button" onClick={() => desk.setRoom("clerk")}>Choose one</button>
          </>
        ) : row.meta === "problem" ? status.model_problem : null}
      </div>
      {line.state === "working" && (
        <div
          className="progress-bar"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={line.percent}
          aria-label={step.label}
        >
          <div className="progress-fill" style={{ width: `${line.percent}%` }} />
        </div>
      )}
      <p className="lib-hint">{step.hint}</p>
      {children}
      {row.start && (
        <button type="button" className="btn" aria-disabled={starting} onClick={() => void start()}>
          {(progress?.done ?? 0) > 0 ? "Start again" : "Start"}
          <span className="sr-only"> {step.label}</span>
        </button>
      )}
      <p className={notice ? "desk-notice" : "status-line"} role="status">{notice}</p>
    </li>
  );
};

export default ModelStepRow;
