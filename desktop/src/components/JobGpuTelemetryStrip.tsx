import type { JobDetail, LocalGpuTelemetry, PeerGpu } from '../types/aether';
import { formatVramMb } from '../utils/format';

interface JobGpuTelemetryStripProps {
  job: JobDetail;
  localGpu: LocalGpuTelemetry | null;
  peerGpus: PeerGpu[];
}

interface ResolvedGpuMetric {
  workerId: string;
  label: string;
  gpuName: string;
  usedVramMb: number;
  totalVramMb: number;
  utilizationPercent: number;
  temperatureC: number | null;
  source: 'local' | 'peer';
}

export function JobGpuTelemetryStrip({
  job,
  localGpu,
  peerGpus,
}: JobGpuTelemetryStripProps) {
  if (job.status !== 'running' && job.status !== 'approved') {
    return null;
  }

  const assignedWorkers: Array<{ workerId: string; label: string }> = [];
  if (job.workers && job.workers.length > 0) {
    const ordered = [...job.workers].sort((a, b) => a.worker_rank - b.worker_rank);
    for (const worker of ordered) {
      const name = worker.worker_name ?? job.target_worker_name ?? 'worker';
      assignedWorkers.push({
        workerId: worker.worker_id,
        label: job.training_mode === 'distributed' ? `R${worker.worker_rank} · ${name}` : name,
      });
    }
  } else if (job.target_worker_id) {
    assignedWorkers.push({
      workerId: job.target_worker_id,
      label: job.target_worker_name ?? 'Assigned GPU',
    });
  }

  const peerByWorkerId = new Map<string, PeerGpu>();
  for (const peer of peerGpus) {
    if (!peerByWorkerId.has(peer.worker_id)) {
      peerByWorkerId.set(peer.worker_id, peer);
    }
  }

  const metrics: ResolvedGpuMetric[] = [];
  for (const target of assignedWorkers) {
    if (localGpu && localGpu.worker_id === target.workerId) {
      metrics.push({
        workerId: target.workerId,
        label: target.label,
        gpuName: localGpu.gpu_name,
        usedVramMb: Math.max(0, localGpu.total_vram_mb - localGpu.available_vram_mb),
        totalVramMb: localGpu.total_vram_mb,
        utilizationPercent: localGpu.utilization_percent,
        temperatureC: localGpu.temperature_c,
        source: 'local',
      });
      continue;
    }

    const peer = peerByWorkerId.get(target.workerId);
    if (peer) {
      metrics.push({
        workerId: target.workerId,
        label: target.label,
        gpuName: peer.gpu_name,
        usedVramMb: Math.max(0, peer.total_vram_mb - peer.free_vram_mb),
        totalVramMb: peer.total_vram_mb,
        utilizationPercent: peer.utilization_percent,
        temperatureC: null,
        source: 'peer',
      });
    }
  }

  if (metrics.length === 0) {
    return null;
  }

  return (
    <div
      className="job-gpu-telemetry-strip"
      aria-label="Live GPU telemetry"
    >
      <div className="job-gpu-telemetry-header">
        <span className="metric-label">Live GPU Telemetry</span>
        <span className="cell-secondary mono-data">
          {job.status === 'running' ? 'Active execution' : 'Assigned · ready'}
        </span>
      </div>

      <div className="job-gpu-telemetry-grid">
        {metrics.map((metric) => {
          const vramPct =
            metric.totalVramMb > 0
              ? Math.min(100, Math.round((metric.usedVramMb / metric.totalVramMb) * 100))
              : 0;
          return (
            <div key={metric.workerId} className="job-gpu-telemetry-row">
              <div className="job-gpu-telemetry-identity">
                <span className="job-gpu-telemetry-label mono-data">
                  {metric.label}
                </span>
                <span className="job-gpu-telemetry-name">{metric.gpuName}</span>
              </div>

              <div className="job-gpu-telemetry-metrics mono-data">
                <div className="job-gpu-vram-wrap">
                  <div className="job-gpu-vram-track" aria-hidden="true">
                    <div
                      className="job-gpu-vram-fill"
                      style={{ width: `${vramPct}%` }}
                    />
                  </div>
                  <span className="job-gpu-stat-value">
                    VRAM {formatVramMb(metric.usedVramMb)} / {formatVramMb(metric.totalVramMb)}
                  </span>
                </div>
                <span className="job-gpu-stat-value">
                  Load {metric.utilizationPercent}%
                </span>
                <span className="job-gpu-stat-value">
                  Temp {metric.temperatureC !== null ? `${metric.temperatureC}°C` : '--'}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
