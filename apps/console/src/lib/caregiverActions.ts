import type { IconName } from '../components/Icon';

export interface CaregiverAction {
  type: string;
  label: string;
  icon: IconName;
  variant: 'primary' | 'ghost' | 'danger' | 'ok';
}

/**
 * Implemented caregiver emergency overrides on `/api/emergency_dispatch`.
 * Every action is spoken aloud via TTSMixer on the device immediately.
 */
export const CAREGIVER_ACTIONS: CaregiverAction[] = [
  {
    type: 'CAREGIVER_HALT',
    label: 'Pause routine guidance',
    icon: 'pause-circle',
    variant: 'danger',
  },
  {
    type: 'CAREGIVER_RESUME',
    label: 'Resume assistance',
    icon: 'play-circle',
    variant: 'ok',
  },
  {
    type: 'CAREGIVER_SAFE_HAVEN_ROUTE',
    label: 'Route to safe haven',
    icon: 'route',
    variant: 'primary',
  },
];
