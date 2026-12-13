import { cx } from '../lib/cx';
import type { CognitiveAgent } from '../lib/types';
import { Card, Chip } from './primitives';

interface AgentsCardProps {
  agents: CognitiveAgent[];
}

/**
 * Carries a DEMO SEQUENCE provenance chip, and it is not decoration.
 *
 * `main.py` publishes `cognitive_agents` from two different places:
 * `_process_video_frame_inner` derives them from the real frame pipeline, and
 * `zmq_hub_loop` overwrites them with a hardcoded script ("Step 3: Navigating
 * Hallway", "Optimal conditions"). The payload does not say which one a given
 * message came from, so this panel cannot claim to be live. Labelling it is the
 * honest option; silently presenting a script as telemetry is not.
 */
export function AgentsCard({ agents }: AgentsCardProps) {
  return (
    <Card
      title="Cognitive agents"
      live="polite"
      aside={
        <Chip
          tone="demo"
          title="main.py publishes this panel from both the live frame pipeline and a scripted loop, and the payload does not distinguish them."
        >
          Demo sequence
        </Chip>
      }
    >
      {agents.length === 0 ? (
        <p className="empty">
          No agent state received yet. This panel fills in with the first
          telemetry frame.
        </p>
      ) : (
        <div className="agents">
          {agents.map((agent) => (
            <div
              key={agent.name}
              className={cx(
                'agent',
                agent.state === 'active' && 'agent--active',
                agent.state === 'warning' && 'agent--warning',
              )}
            >
              <span className="agent__name">{agent.name}</span>
              <span className="agent__status">{agent.status || 'Idle'}</span>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
