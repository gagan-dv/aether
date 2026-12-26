import { useCallback, useRef, useState, type MutableRefObject } from 'react';
import { getErrorMessage } from '../utils/errors';
import type { LocalWorkerState } from '../services/workersApi';
import type { LocalGpuTelemetry, LocalWorkerSummary } from '../types/aether';

interface LocalWorkerInterlockAdapter {
  getLocalWorkerState: () => Promise<LocalWorkerState>;
  toggleGpuSharing: (workerId: string, nextEnabled: boolean) => Promise<LocalGpuTelemetry>;
}

export function useLocalWorkerInterlock(
  adapter: LocalWorkerInterlockAdapter,
  mountedRef: MutableRefObject<boolean>,
) {
  const [localGpu, setLocalGpu] = useState<LocalGpuTelemetry | null>(null);
  const [localWorker, setLocalWorker] = useState<LocalWorkerSummary | null>(null);
  const [workerError, setWorkerError] = useState<string | null>(null);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);

  const workerEpochRef = useRef(0);
  const toggleEpochRef = useRef(0);
  const isTogglingRef = useRef(false);
  const localGpuRef = useRef<LocalGpuTelemetry | null>(localGpu);
  localGpuRef.current = localGpu;

  const refreshLocalWorker = useCallback(async () => {
    if (isTogglingRef.current) return;
    const startToggleEpoch = toggleEpochRef.current;
    const epoch = ++workerEpochRef.current;
    try {
      const state = await adapter.getLocalWorkerState();
      if (
        !mountedRef.current ||
        epoch !== workerEpochRef.current ||
        toggleEpochRef.current !== startToggleEpoch
      ) {
        return;
      }
      setLocalGpu(state.localGpu);
      setLocalWorker(state.localWorker);
      setWorkerError(null);
    } catch (error) {
      if (
        !mountedRef.current ||
        epoch !== workerEpochRef.current ||
        toggleEpochRef.current !== startToggleEpoch
      ) {
        return;
      }
      setWorkerError(
        getErrorMessage(
          error,
          'Unable to reach Aether backend for live GPU telemetry.',
        ),
      );
    }
  }, [adapter, mountedRef]);

  const toggleLocalGpuSharing = useCallback(async () => {
    const previousGpu = localGpuRef.current;
    if (!previousGpu || isTogglingRef.current || !previousGpu.worker_id) {
      return;
    }
    const workerId = previousGpu.worker_id;
    const nextEnabled = !previousGpu.sharing_enabled;
    toggleEpochRef.current += 1;

    setWorkerError(null);
    setLocalGpu((prev) =>
      prev
        ? {
            ...prev,
            sharing_enabled: nextEnabled,
            worker_status:
              prev.worker_status === 'offline' || prev.worker_status === 'busy'
                ? prev.worker_status
                : nextEnabled
                  ? 'online_ready'
                  : 'sharing_paused',
          }
        : prev,
    );

    isTogglingRef.current = true;
    setIsTogglingSharing(true);
    try {
      const confirmedGpu = await adapter.toggleGpuSharing(workerId, nextEnabled);
      toggleEpochRef.current += 1;
      if (mountedRef.current) {
        setLocalGpu(confirmedGpu);
        setLocalWorker((prev) =>
          prev && prev.worker_id === workerId
            ? { ...prev, sharing_enabled: confirmedGpu.sharing_enabled }
            : prev,
        );
      }
    } catch (error) {
      toggleEpochRef.current += 1;
      if (mountedRef.current) {
        setLocalGpu(previousGpu);
        setWorkerError(getErrorMessage(error, 'Failed to update GPU sharing state.'));
      }
    } finally {
      isTogglingRef.current = false;
      if (mountedRef.current) {
        setIsTogglingSharing(false);
      }
    }
  }, [adapter, mountedRef]);

  return {
    localGpu,
    localWorker,
    workerError,
    isTogglingSharing,
    refreshLocalWorker,
    toggleLocalGpuSharing,
  };
}
