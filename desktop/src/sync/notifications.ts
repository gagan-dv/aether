import type { JobDetail, JobEvent, JobsListSnapshot } from '../types/aether';
import { isPendingIncomingApproval } from '../utils/domainPolicy';

let pendingPermissionRequest: Promise<NotificationPermission> | null = null;

function requestNotificationPermissionOnce(): Promise<NotificationPermission> {
  if (!pendingPermissionRequest) {
    pendingPermissionRequest = Notification.requestPermission().finally(() => {
      pendingPermissionRequest = null;
    });
  }
  return pendingPermissionRequest;
}

export function emitNativeNotification(
  title: string,
  body: string,
  tag: string,
  onClick?: () => void,
): void {
  if (typeof Notification === 'undefined') {
    return;
  }
  const show = () => {
    try {
      const notification = new Notification(title, { body, tag });
      if (onClick) {
        notification.onclick = () => {
          if (typeof window !== 'undefined') {
            window.focus?.();
          }
          onClick();
        };
      }
    } catch {
      // Ignore Notification constructor errors in restricted environments.
    }
  };

  if (Notification.permission === 'granted') {
    show();
    return;
  }
  if (
    Notification.permission === 'default' &&
    typeof Notification.requestPermission === 'function'
  ) {
    void requestNotificationPermissionOnce()
      .then((permission) => {
        if (permission === 'granted') {
          show();
        }
      })
      .catch(() => undefined);
  }
}

export interface JobNotificationTracker {
  notifyForSnapshot: (snapshot: JobsListSnapshot) => void;
  notifyForStreamEvent: (event: JobEvent, detail: JobDetail | null) => void;
}

/**
 * Deduplicates desktop notifications across snapshots and WebSocket events.
 * Seeds on the first snapshot so pre-existing pending/completed jobs never spam on startup.
 */
export function createJobNotificationTracker(
  userId: string,
  onOpenJob: (jobId: string) => void,
  notify: typeof emitNativeNotification = emitNativeNotification,
): JobNotificationTracker {
  let seeded = false;
  const notifiedApprovalKeys = new Set<string>();
  const notifiedTerminalKeys = new Set<string>();
  const notifiedEventIds = new Set<string>();

  return {
    notifyForSnapshot(snapshot) {
      const pendingIncoming = snapshot.received_jobs.filter(isPendingIncomingApproval);
      const terminalSent = snapshot.sent_jobs.filter(
        (job) => job.status === 'completed' || job.status === 'failed',
      );

      if (!seeded) {
        seeded = true;
        for (const job of pendingIncoming) {
          notifiedApprovalKeys.add(`approval:${job.job_id}`);
        }
        for (const job of terminalSent) {
          notifiedTerminalKeys.add(`terminal:${job.job_id}:${job.status}`);
        }
        return;
      }

      for (const job of pendingIncoming) {
        const key = `approval:${job.job_id}`;
        if (notifiedApprovalKeys.has(key)) continue;
        notifiedApprovalKeys.add(key);
        notify(
          'Job Awaiting Approval',
          `${job.sender_name} submitted "${job.job_name}"`,
          key,
          () => onOpenJob(job.job_id),
        );
      }

      for (const job of terminalSent) {
        const key = `terminal:${job.job_id}:${job.status}`;
        if (notifiedTerminalKeys.has(key)) continue;
        notifiedTerminalKeys.add(key);
        const label = job.status === 'completed' ? 'Completed' : 'Failed';
        notify(
          `Job ${label}`,
          `"${job.job_name}" ${
            job.status === 'completed'
              ? 'finished successfully.'
              : 'failed during execution.'
          }`,
          key,
          () => onOpenJob(job.job_id),
        );
      }
    },

    notifyForStreamEvent(event, detail) {
      if (!event.event_id || notifiedEventIds.has(event.event_id)) {
        return;
      }
      notifiedEventIds.add(event.event_id);

      if (!seeded || !detail) {
        return;
      }
      if (
        (event.event_type === 'job_completed' || event.event_type === 'job_failed') &&
        detail.sender_user_id === userId
      ) {
        const status = event.event_type === 'job_completed' ? 'completed' : 'failed';
        const key = `terminal:${detail.job_id}:${status}`;
        if (notifiedTerminalKeys.has(key)) return;
        notifiedTerminalKeys.add(key);
        notify(
          `Job ${status === 'completed' ? 'Completed' : 'Failed'}`,
          `"${detail.job_name}" ${
            status === 'completed'
              ? 'finished successfully.'
              : 'failed during execution.'
          }`,
          event.event_id,
          () => onOpenJob(detail.job_id),
        );
      }
    },
  };
}
