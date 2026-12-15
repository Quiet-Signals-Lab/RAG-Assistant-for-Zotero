import React, { useCallback, useEffect, useRef, useState } from "react";
import { statusOf } from "../../api/client";
import { getBuildStatus, getEstimate, pauseBuild, regroup, startBuild, stopRegroup, type BuildStatus } from "../../api/graph";
import { deskModel } from "../../api/search";
import { useSettings } from "../../contexts/SettingsContext";
import type { DeskModel } from "../../types/desk";
import { cloudHint, MODEL_STEPS } from "./aspects";
import { onlineLine, stepLine, stopLabel } from "./logic";
import Menu from "./Menu";
import ModelStepRow from "./ModelStepRow";
import { LOOK_FOR, lookFor } from "./things.ts";

const POLL_MS = 1500; // the interval Library uses to follow indexing

const STEPS: { key: string; label: string }[] = [
  { key: "citations", label: "Citations between your papers" },
  { key: "similar", label: "Similar passages" },
];

// Shelved for 0.8.0: the two model steps have never been run over a whole library, and most of what the second finds is
// shown only on screens that are shelved too. The rows, the "Look for" list and the cloud switch come back with this.
const MODEL_STEPS_SHOWN = false;

const messageOf = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

/** Library's Connections section: progress of the build, one button, and the online lookup switch. */
const BuildSection: React.FC<{ indexing: boolean }> = ({ indexing }) => {
  const { settings, updateSettings, availableProviders } = useSettings();
  const [status, setStatus] = useState<BuildStatus | null>(null);
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [pausing, setPausing] = useState(false);
  const [model, setModel] = useState<DeskModel | null>(null);
  const [passages, setPassages] = useState<number | null>(null);
  const [savingCloud, setSavingCloud] = useState(false);
  const [groupNotice, setGroupNotice] = useState("");
  const [stopping, setStopping] = useState(false);
  const [lookError, setLookError] = useState("");
  const [savingLook, setSavingLook] = useState(false);
  const wasIndexing = useRef(indexing);
  const polling = useRef(false);

  const refresh = useCallback(async () => {
    if (polling.current) return; // a slow answer must not be overtaken by the next poll
    polling.current = true;
    try {
      setStatus(await getBuildStatus());
    } catch {
      // one miss must not stop a running build from being followed
    } finally {
      polling.current = false;
    }
  }, []);

  // The status says whether a model can run the model steps, so it is asked again when the model or switch changes.
  useEffect(() => { void refresh(); }, [refresh, settings.graphCloud, settings.activeProviderId, settings.activeModel, settings.providers]);

  // The build starts by itself when indexing ends.
  useEffect(() => {
    if (wasIndexing.current && !indexing) {
      setNotice(""); // "Wait for indexing to finish." is no longer true
      void refresh();
    }
    wasIndexing.current = indexing;
  }, [indexing, refresh]);

  const running = status?.running === true;
  const regrouping = status?.regrouping === true;


  useEffect(() => {
    deskModel().then(setModel).catch(() => setModel(null));
  }, [settings.activeProviderId, settings.activeModel, settings.providers]);

  // How much would be sent: asked when the switch is shown and again once a run has stopped.
  const cloud = model?.cloud === true;
  useEffect(() => {
    if (!MODEL_STEPS_SHOWN || !cloud || running) return;
    let current = true;
    getEstimate(MODEL_STEPS.map((s) => s.key)).then((e) => current && setPassages(e.passages), () => current && setPassages(null));
    return () => { current = false; };
  }, [cloud, running]);

  // Pausing takes until the paper in hand is done; the button says so until the build has stopped.
  useEffect(() => {
    if (!pausing || running) return;
    setPausing(false);
    setNotice("Paused. Update connections carries on where it stopped.");
  }, [pausing, running]);
  // Stopping takes until the model call in hand is answered; the button says so until the regroup has ended.
  useEffect(() => {
    if (!stopping || regrouping) return;
    setStopping(false);
    setGroupNotice("Grouping stopped. Kinds it had finished stay grouped.");
  }, [stopping, regrouping]);
  useEffect(() => {
    if (!running && !regrouping) return;
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(); }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, regrouping, refresh]);

  async function toggleButton() {
    setNotice("");
    try {
      if (running) {
        await pauseBuild();
        setPausing(true);
        setNotice("Pausing after the paper it is on…");
      } else {
        await startBuild();
        setNotice("Updating connections.");
      }
    } catch (error) {
      setNotice(messageOf(error)); // 409 while indexing: "Wait for indexing to finish."
    }
    await refresh();
  }

  async function setOnline(on: boolean) {
    if (saving) return;
    setSaving(true);
    setNotice("");
    try {
      await updateSettings({ graphOnlineCitations: on });
    } catch (error) {
      setNotice(messageOf(error));
      setSaving(false);
      return;
    }
    if (on) {
      try {
        await startBuild();
        setNotice("Updating connections.");
      } catch (error) {
        // The switch did save; only the start was refused.
        setNotice(`The setting is saved. ${statusOf(error) === 409 ? messageOf(error) : `The update did not start: ${messageOf(error)}`}`);
      }
    }
    setSaving(false);
    await refresh();
  }

  async function setCloud(on: boolean) {
    if (savingCloud) return;
    setSavingCloud(true);
    setNotice("");
    try {
      await updateSettings({ graphCloud: on }); // only saves; the reader starts a step in its row
    } catch (error) {
      setNotice(messageOf(error));
    }
    setSavingCloud(false);
  }

  async function regroupAll() {
    if (regrouping) return;
    setGroupNotice("");
    try {
      const { started } = await regroup(settings.graphCloud === true);
      setGroupNotice(started ? "Grouping again. Your corrections are followed; answers the model already gave are reused." : "Grouping did not start.");
    } catch (error) {
      setGroupNotice(messageOf(error));
    }
    await refresh();
  }

  async function stopGrouping() {
    if (stopping) return;
    setStopping(true);
    try {
      await stopRegroup();
    } catch (error) {
      setStopping(false);
      setGroupNotice(messageOf(error));
    }
    await refresh();
  }

  async function setLook(key: string, on: boolean) {
    if (savingLook) return; // a second tick would build on settings that do not hold the first yet
    setSavingLook(true);
    setLookError("");
    try {
      await updateSettings({ graphLookFor: { ...lookFor(settings.graphLookFor), [key]: on } });
    } catch (error) {
      setLookError(messageOf(error));
    }
    setSavingLook(false);
  }

  const steps = status?.steps ?? {};
  const providerLabel = availableProviders.find((p) => p.id === settings.activeProviderId)?.label ?? "your cloud provider";
  const referencesLeft = (steps.references?.total ?? 0) > 0 && stepLine(steps.references, running).state !== "done";
  const rows = STEPS.map(({ key, label }) => {
    const reading = key === "citations" && referencesLeft;
    const line = stepLine(reading ? steps.references : steps[key], running);
    return { key, label, line, text: (reading ? "reading reference lists · " : "") + line.text };
  });
  const online = settings.graphOnlineCitations === true;

  return (
    <section className="lib-section" aria-labelledby="graph-build-title">
      <div className="lib-action-row">
        <h3 id="graph-build-title" className="scope-section-title">Connections</h3>
        <button
          type="button"
          className={running || rows.every((r) => r.line.state === "done") ? "btn" : "btn btn--primary"}
          aria-disabled={pausing}
          onClick={() => !pausing && toggleButton()}
        >
          {pausing ? "Pausing…" : running ? "Pause" : "Update connections"}
        </button>
      </div>
      <p className={notice ? "desk-notice" : "status-line"} role="status">{notice}</p>
      <p className="lib-hint">
        Finds which of your papers cite each other and which have similar passages. It runs by itself after a sync adds papers, and needs no language model.
      </p>
      <ul className="build-steps">
        {rows.map(({ key, label, line, text }) => (
          <li key={key}>
            {label} · <span className={line.state === "done" ? "build-step__state--done" : undefined}>{text}</span>
            {line.state === "working" && (
              <div
                className="progress-bar"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={line.percent}
                aria-label={label}
              >
                <div className="progress-fill" style={{ width: `${line.percent}%` }} />
              </div>
            )}
          </li>
        ))}
        {MODEL_STEPS_SHOWN && status && MODEL_STEPS.map((step) => (
          <ModelStepRow key={step.key} step={step} status={status} model={model} onStarted={() => void refresh()}>
            {step.key === "things" && (
              <>
                <div className="build-step__meta build-step__actions">
                  {regrouping && <span>grouping again</span>}
                  {regrouping && (
                    <button type="button" className="btn btn--primary" aria-disabled={stopping} onClick={() => void stopGrouping()}>
                      {stopLabel(stopping)}
                    </button>
                  )}
                  <Menu label="More…" ariaLabel={`More for ${step.label.toLocaleLowerCase()}`}>
                    {(close) => (
                      <button type="button" className="btn" aria-disabled={regrouping} onClick={() => { close(); void regroupAll(); }}>
                        Group everything again
                      </button>
                    )}
                  </Menu>
                </div>
                {status.regroup_error && !regrouping && <p className="desk-notice desk-notice--error">{status.regroup_error}</p>}
                <p className={groupNotice ? "desk-notice" : "status-line"} role="status">{groupNotice}</p>
              </>
            )}
          </ModelStepRow>
        ))}
      </ul>
      {status?.error && <p className="desk-notice desk-notice--error">{status.error}</p>}
      {MODEL_STEPS_SHOWN && cloud && (
        <label className="clerk-job">
          <input
            type="checkbox"
            checked={settings.graphCloud === true}
            aria-busy={savingCloud}
            onChange={(e) => void setCloud(e.target.checked)}
          />
          <span className="clerk-job__text">
            <span className="clerk-job__label">Use my cloud model for this</span>
            <span className="clerk-job__hint">{cloudHint(providerLabel, passages)}</span>
          </span>
        </label>
      )}
      {MODEL_STEPS_SHOWN && <fieldset className="clerk-room__jobs">
        <legend className="desk-label">Look for</legend>
        {LOOK_FOR.map(({ key, label }) => (
          <label key={key} className="clerk-job">
            <input type="checkbox" checked={lookFor(settings.graphLookFor)[key]} aria-busy={savingLook} onChange={(e) => void setLook(key, e.target.checked)} />
            <span className="clerk-job__text">
              <span className="clerk-job__label">{label}</span>
              {key === "sources" && (
                <span className="clerk-job__hint">People, places and periods are matched by identical wording only, and shown as the same name.</span>
              )}
            </span>
          </label>
        ))}
        <p className="lib-hint">Changes apply to the next run. Turning a kind off hides it; turning it back on shows it again.</p>
        {lookError && <p className="desk-notice desk-notice--error" role="alert">{lookError}</p>}
      </fieldset>}
      <fieldset className="clerk-room__jobs">
        <legend className="desk-label">Online</legend>
        <label className="clerk-job">
          <input type="checkbox" checked={online} aria-busy={saving} onChange={(e) => void setOnline(e.target.checked)} />
          <span className="clerk-job__text">
            <span className="clerk-job__label">Look up citations on Semantic Scholar</span>
            <span className="clerk-job__hint">
              Off: nothing is sent. On: the DOI of each paper that has one is sent to Semantic Scholar to fetch its reference list, and citations found there are added. Turning it off stops new lookups; citations already found stay.
            </span>
          </span>
        </label>
        {online && <p className="lib-hint">{onlineLine(steps.online)}</p>}
      </fieldset>
    </section>
  );
};

export default BuildSection;
