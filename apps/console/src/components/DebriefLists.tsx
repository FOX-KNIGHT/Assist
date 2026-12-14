import type { DebriefData } from '../lib/types';

/** Shared between the debrief dialog and the caregiver panel. */
export function DebriefLists({ debrief }: { debrief: DebriefData }) {
  const learnings = debrief.wisdom?.generalized_learnings ?? [];
  const risks = debrief.wisdom?.high_risk_zones ?? [];

  return (
    <>
      <div>
        <p className="section__title">Generalised learnings</p>
        {learnings.length ? (
          <ul className="list">
            {learnings.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        ) : (
          <p className="empty">None returned for this trip.</p>
        )}
      </div>

      <div>
        <p className="section__title">High-risk zones</p>
        {risks.length ? (
          <ul className="list list--risk">
            {risks.map((z, i) => (
              <li key={i}>{z}</li>
            ))}
          </ul>
        ) : (
          <p className="empty">None returned for this trip.</p>
        )}
      </div>
    </>
  );
}
