import { useCallback, useEffect, useMemo, useState } from 'react';
import { AgentsCard } from './components/AgentsCard';
import { AuthGate } from './components/AuthGate';
import { CaregiverControls } from './components/CaregiverControls';
import { FaceCard } from './components/FaceCard';
import { HonestyBar } from './components/HonestyBar';
import { MemoryCard } from './components/MemoryCard';
import { DebriefDialog, SosTakeover, VoiceQueryDialog } from './components/Overlays';
import { ReasoningTrail } from './components/ReasoningTrail';
import { CriticalAlertRegion, StatusSpine } from './components/StatusSpine';
import { TopBar } from './components/TopBar';
import { VisionFeed } from './components/VisionFeed';
import { VitalsCard } from './components/VitalsCard';
import { useTelemetry } from './hooks/useTelemetry';
import { apiFetch, clearApiKey, describeError, getApiKey, setApiKey, setUnauthorizedHandler } from './lib/api';
import { deriveSpine } from './lib/status';
import type { DebriefData, HonestyFeatures } from './lib/types';

export function Dashboard() {
  const [hasKey, setHasKey] = useState<boolean>(() => Boolean(getApiKey()));
  const [authError, setAuthError] = useState<string | null>(null);
  const [honesty, setHonesty] = useState<HonestyFeatures | null>(null);
  const [honestyOpen, setHonestyOpen] = useState(false);

  const [assistancePaused, setAssistancePaused] = useState(false);
  const [caregiverOpen, setCaregiverOpen] = useState(false);
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [voicePending, setVoicePending] = useState(false);

  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [actionStatus, setActionStatus] = useState<string | null>(null);
  const [smsStatus, setSmsStatus] = useState<string | null>(null);
  const [debrief, setDebrief] = useState<DebriefData | null>(null);
  const [debriefOpen, setDebriefOpen] = useState(false);
  const [consolidating, setConsolidating] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [approvingFace, setApprovingFace] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const handleRejected = useCallback(() => {
    clearApiKey();
    setHasKey(false);
    setAssistancePaused(false);
    setHonesty(null);
    setDebrief(null);
    setDebriefOpen(false);
    setActionStatus(null);
    setSmsStatus(null);
    setCaregiverOpen(false);
    setVoiceOpen(false);
    setAuthError('Dashboard API key rejected. Enter the backend DASHBOARD_API_KEY.');
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(handleRejected);
    return () => setUnauthorizedHandler(null);
  }, [handleRejected]);

  const telemetryHandle = useTelemetry({
    enabled: hasKey,
    onRejected: handleRejected,
  });

  // Periodic tick so the status spine elapsed phrasing stays honest without noisy diffs.
  useEffect(() => {
    if (!hasKey) return;
    const id = setInterval(() => setNowMs(Date.now()), 5000);
    return () => clearInterval(id);
  }, [hasKey]);

  const { appendLog } = telemetryHandle;

  // Load feature verification honesty matrix once authenticated.
  useEffect(() => {
    if (!hasKey) return;
    let cancelled = false;
    apiFetch('/api/honesty_status')
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => {
        if (!cancelled && payload?.features) {
          setHonesty(payload.features as HonestyFeatures);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          appendLog('warning', describeError(err));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [hasKey, appendLog]);

  const handleKeySubmit = (key: string) => {
    setApiKey(key);
    setAuthError(null);
    setHasKey(true);
  };

  const handleEmergencyAction = async (type: string) => {
    setPendingAction(type);
    setActionStatus(null);
    setSmsStatus(null);
    try {
      const res = await apiFetch('/api/emergency_dispatch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          alert_type: type,
          confidence_score: 1.0,
          user_id: 'BLIND_USER_001',
        }),
      });
      const data = await res.json();
      setActionStatus(data.status ?? 'Dispatched');
      setSmsStatus(data.sms_status ?? null);
      if (type === 'CAREGIVER_HALT') setAssistancePaused(true);
      if (type === 'CAREGIVER_RESUME') setAssistancePaused(false);
      telemetryHandle.appendLog('info', `Caregiver action: ${data.status ?? type}`);
    } catch (e) {
      telemetryHandle.appendLog('critical', `Caregiver action failed: ${describeError(e)}`);
      setActionStatus(describeError(e));
    } finally {
      setPendingAction(null);
    }
  };

  const handleEndTrip = async () => {
    setConsolidating(true);
    try {
      const res = await apiFetch('/api/end_trip', { method: 'POST' });
      const data = (await res.json()) as DebriefData;
      setDebrief(data);
      setDebriefOpen(true);
      telemetryHandle.appendLog('success', 'Trip consolidated into episodic debrief.');
    } catch (e) {
      telemetryHandle.appendLog('warning', `Trip debrief failed: ${describeError(e)}`);
    } finally {
      setConsolidating(false);
    }
  };

  const handleCleanMemory = async () => {
    setCleaning(true);
    try {
      const res = await apiFetch('/api/memory_cleanup', { method: 'POST' });
      const data = await res.json();
      telemetryHandle.appendLog('info', data.status ?? 'Memory cleanup complete.');
    } catch (e) {
      telemetryHandle.appendLog('warning', `Memory cleanup failed: ${describeError(e)}`);
    } finally {
      setCleaning(false);
    }
  };

  const handleVoiceSubmit = async (query: string) => {
    setVoicePending(true);
    try {
      const res = await apiFetch('/api/voice_query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query }),
      });
      const data = await res.json();
      telemetryHandle.appendLog('info', `Voice query "${query}": ${data.response ?? 'OK'}`);
      setVoiceOpen(false);
    } catch (e) {
      telemetryHandle.appendLog('warning', `Voice query failed: ${describeError(e)}`);
    } finally {
      setVoicePending(false);
    }
  };

  const handleApproveFace = async (pid: string) => {
    setApprovingFace(true);
    try {
      const res = await apiFetch(`/api/face/approve/${encodeURIComponent(pid)}`, {
        method: 'POST',
      });
      if (res.ok) {
        telemetryHandle.markFaceApproved();
        telemetryHandle.appendLog('success', `Face ${pid} approved by caregiver.`);
      } else {
        telemetryHandle.appendLog('warning', `Face approval rejected (HTTP ${res.status}).`);
      }
    } catch (e) {
      telemetryHandle.appendLog('warning', `Face approval failed: ${describeError(e)}`);
    } finally {
      setApprovingFace(false);
    }
  };

  const lastEventAt = telemetryHandle.logs.length
    ? telemetryHandle.logs[telemetryHandle.logs.length - 1].at
    : null;

  const spine = useMemo(
    () =>
      deriveSpine({
        link: telemetryHandle.link,
        telemetry: telemetryHandle.telemetry,
        assistancePaused,
        alert: telemetryHandle.criticalAlert,
        plannerStatus: telemetryHandle.telemetry.motionState
          ? `Motion: ${telemetryHandle.telemetry.motionState}`
          : null,
        lastEventAt,
        now: nowMs,
      }),
    [telemetryHandle.link, telemetryHandle.telemetry, assistancePaused, telemetryHandle.criticalAlert, lastEventAt, nowMs],
  );

  if (!hasKey) {
    return <AuthGate error={authError} onSubmit={handleKeySubmit} />;
  }

  return (
    <div className="app">
      <TopBar
        link={telemetryHandle.link}
        telemetry={telemetryHandle.telemetry}
        onVoiceQuery={() => setVoiceOpen(true)}
        onOpenCaregiver={() => setCaregiverOpen(true)}
      />

      <HonestyBar
        features={honesty}
        expanded={honestyOpen}
        onToggle={() => setHonestyOpen((o) => !o)}
      />

      <CriticalAlertRegion
        alert={telemetryHandle.criticalAlert}
        onDismiss={telemetryHandle.dismissAlert}
      />

      <main className="main">
        <StatusSpine
          state={spine}
          activeThreats={telemetryHandle.telemetry.activeThreat ? 1 : 0}
          threatEvents={telemetryHandle.telemetry.threatEvents}
          countKnown={telemetryHandle.telemetry.updatedAt !== null}
        />

        <div className="grid">
          <div className="col">
            <VitalsCard
              telemetry={telemetryHandle.telemetry}
              link={telemetryHandle.link}
              nowMs={nowMs}
            />
            <FaceCard
              match={telemetryHandle.faceMatch}
              approving={approvingFace}
              onApprove={handleApproveFace}
              onDismiss={telemetryHandle.clearFace}
            />
          </div>

          <VisionFeed
            frame={telemetryHandle.videoFrame}
            telemetry={telemetryHandle.telemetry}
          />

          <div className="col">
            <AgentsCard agents={telemetryHandle.agents} />
            <MemoryCard
              objective={
                telemetryHandle.telemetry.motionState
                  ? `State: ${telemetryHandle.telemetry.motionState}`
                  : 'Awaiting telemetry'
              }
              consolidating={consolidating}
              cleaning={cleaning}
              onEndTrip={handleEndTrip}
              onCleanMemory={handleCleanMemory}
            />
            <ReasoningTrail logs={telemetryHandle.logs} />
          </div>
        </div>
      </main>

      {caregiverOpen && telemetryHandle.sosSince === null ? (
        <CaregiverControls
          telemetry={telemetryHandle.telemetry}
          assistancePaused={assistancePaused}
          sosActive={false}
          pendingAction={pendingAction}
          actionStatus={actionStatus}
          smsStatus={smsStatus}
          debrief={debrief}
          onAction={handleEmergencyAction}
          onClose={() => setCaregiverOpen(false)}
        />
      ) : null}

      {telemetryHandle.sosSince !== null ? (
        <SosTakeover
          since={telemetryHandle.sosSince}
          safeHavenPending={pendingAction === 'CAREGIVER_SAFE_HAVEN_ROUTE'}
          actionStatus={actionStatus}
          smsStatus={smsStatus}
          onRouteSafeHaven={() => handleEmergencyAction('CAREGIVER_SAFE_HAVEN_ROUTE')}
          onDismiss={telemetryHandle.dismissSos}
        />
      ) : null}

      {debriefOpen && debrief ? (
        <DebriefDialog data={debrief} onClose={() => setDebriefOpen(false)} />
      ) : null}

      {voiceOpen ? (
        <VoiceQueryDialog
          pending={voicePending}
          onSubmit={handleVoiceSubmit}
          onClose={() => setVoiceOpen(false)}
        />
      ) : null}
    </div>
  );
}
