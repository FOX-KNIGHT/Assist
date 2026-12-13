import { cx } from '../lib/cx';
import { fmtInt } from '../lib/format';
import type { Detection, Telemetry } from '../lib/types';
import { Icon } from './Icon';
import { Card, Chip } from './primitives';

interface VisionFeedProps {
  frame: string | null;
  telemetry: Telemetry;
}

/**
 * Portrait 9:16 stage, letterboxed, never cropped.
 *
 * The previous build used `object-fit: cover` on a portrait phone frame inside
 * a landscape box, which is why the demo screenshots show a sideways face. A
 * monitoring instrument that silently crops the scene is worse than one that
 * shows bars: the caregiver cannot tell what was cut off.
 *
 * The inner `.feed__media` element is sized to the frame's *own* aspect ratio
 * rather than the stage's, so the detection overlay is exactly coincident with
 * the pixels it describes. Percentage positions taken against the letterboxed
 * stage would drift by the size of the bars.
 */
export function VisionFeed({ frame, telemetry }: VisionFeedProps) {
  const { frameWidth, frameHeight, detections } = telemetry;
  const haveFrameSize =
    frameWidth !== null &&
    frameHeight !== null &&
    frameWidth > 0 &&
    frameHeight > 0;

  return (
    <Card
      title="Spatial vision feed"
      className="feed"
      bodyClassName="card__body--flush"
      aside={<Icon name="crosshair" size={16} />}
    >
      <div className="feed__stage">
        <div className="feed__frame">
          {frame ? (
            <div
              className="feed__media"
              style={
                haveFrameSize
                  ? { aspectRatio: `${frameWidth} / ${frameHeight}` }
                  : undefined
              }
            >
              <img
                className="feed__img"
                src={frame}
                alt="Live camera frame from the assistant. Faces are blurred on the device before the frame leaves it."
              />

              {haveFrameSize && detections.length > 0 ? (
                <div className="feed__overlay">
                  {detections.map((d, i) => (
                    <DetectionBox
                      key={`${d.label}-${i}`}
                      detection={d}
                      frameWidth={frameWidth}
                      frameHeight={frameHeight}
                    />
                  ))}
                </div>
              ) : null}

              <Icon name="crosshair" size={26} className="reticle" />
            </div>
          ) : (
            <div className="feed__empty">
              <Icon name="video-off" size={22} />
              <p>
                No frame received yet. Frames arrive over{' '}
                <code>/ws/telemetry</code> once the vision path is running.
              </p>
            </div>
          )}
        </div>
      </div>

      <div className="feed__caption">
        <div className="feed__chips">
          <Chip>
            frame age{' '}
            {telemetry.frameAgeMs === null
              ? '—'
              : `${fmtInt(telemetry.frameAgeMs)} ms`}
          </Chip>
          <Chip icon="blur">faces blurred on device</Chip>
          <Chip>source {telemetry.visionSource ?? '—'}</Chip>
        </div>
        <Chip
          tone={telemetry.intrinsicsDerived === true ? 'demo' : 'neutral'}
          title="Monocular depth needs real camera intrinsics. Derived intrinsics make every distance look plausible and be wrong."
        >
          intrinsics:{' '}
          {telemetry.intrinsicsDerived === null
            ? '—'
            : telemetry.intrinsicsDerived
              ? 'derived'
              : 'real'}
        </Chip>
      </div>
    </Card>
  );
}

interface DetectionBoxProps {
  detection: Detection;
  frameWidth: number;
  frameHeight: number;
}

function DetectionBox({
  detection,
  frameWidth,
  frameHeight,
}: DetectionBoxProps) {
  const left = clampPct((detection.x / frameWidth) * 100);
  const top = clampPct((detection.y / frameHeight) * 100);
  const width = clampPct((detection.width / frameWidth) * 100);
  const height = clampPct((detection.height / frameHeight) * 100);
  const hazard = detection.hazard_level >= 3;
  // A box hugging the top edge would push its label out of the frame.
  const labelInside = top < 8;

  return (
    <div
      className={cx(
        'det',
        hazard && 'det--hazard',
        labelInside && 'det--label-inside',
      )}
      style={{
        left: `${left}%`,
        top: `${top}%`,
        width: `${width}%`,
        height: `${height}%`,
      }}
    >
      <span className="det__label">
        {detection.label}
        {detection.depth_m !== null ? ` · ${detection.depth_m.toFixed(1)} m` : ''}
      </span>
    </div>
  );
}

function clampPct(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.min(100, Math.max(0, v));
}
