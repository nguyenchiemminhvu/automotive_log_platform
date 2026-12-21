import type { ComponentType } from 'react';
import { Mail, MessagesSquare, type LucideIcon } from 'lucide-react';
import { EmailDialog } from './EmailDialog';
import type { ShareDialogProps } from './ShareDialog';
import { TeamsDialog } from './TeamsDialog';

export interface SendTarget {
  id: string;
  label: string;
  icon: LucideIcon;
  Dialog: ComponentType<ShareDialogProps>;
}

/** The "Send via" submenu. Add an app here; the menu itself does not change. */
export const SEND_TARGETS: SendTarget[] = [
  { id: 'email', label: 'Email', icon: Mail, Dialog: EmailDialog },
  { id: 'teams', label: 'Teams', icon: MessagesSquare, Dialog: TeamsDialog },
];
