import dgram from 'node:dgram';
import os from 'node:os';

export interface LanDiscoveredServer {
  ip: string;
  port: number;
  url: string;
  hostname?: string;
  source: 'udp' | 'mdns';
}

const DISCOVERY_PROBE = Buffer.from('AETHER_DISCOVER', 'utf-8');
const DISCOVERY_PORT = 37020;
const MDNS_ADDR = '224.0.0.251';
const MDNS_PORT = 5353;
const SCAN_WINDOW_MS = 850;

function ipv4ToInt(ip: string): number | null {
  const parts = ip.split('.').map(Number);
  if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
    return null;
  }
  return (((parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]) >>> 0);
}

function intToIpv4(num: number): string {
  return [
    (num >>> 24) & 255,
    (num >>> 16) & 255,
    (num >>> 8) & 255,
    num & 255,
  ].join('.');
}

function collectBroadcastTargets(): string[] {
  const targets = new Set<string>(['255.255.255.255']);
  const interfaces = os.networkInterfaces();
  for (const entries of Object.values(interfaces)) {
    if (!entries) continue;
    for (const entry of entries) {
      if (entry.family !== 'IPv4' || entry.internal) continue;
      const addrInt = ipv4ToInt(entry.address);
      const maskInt = ipv4ToInt(entry.netmask);
      if (addrInt === null || maskInt === null) continue;
      const broadcastInt = ((addrInt & maskInt) | (~maskInt >>> 0)) >>> 0;
      targets.add(intToIpv4(broadcastInt));
    }
  }
  return Array.from(targets);
}

function buildMdnsPtrQuery(serviceName: string): Buffer {
  const labels = serviceName
    .split('.')
    .filter(Boolean)
    .flatMap((part) => {
      const bytes = Buffer.from(part, 'utf-8');
      return [bytes.length, ...bytes];
    });
  const header = Buffer.from([
    0x00, 0x00, // Transaction ID
    0x00, 0x00, // Standard query flags
    0x00, 0x01, // QDCOUNT = 1
    0x00, 0x00, // ANCOUNT
    0x00, 0x00, // NSCOUNT
    0x00, 0x00, // ARCOUNT
  ]);
  const qname = Buffer.from([...labels, 0x00]);
  const qtail = Buffer.from([
    0x00, 0x0c, // QTYPE = PTR (12)
    0x00, 0x01, // QCLASS = IN
  ]);
  return Buffer.concat([header, qname, qtail]);
}

function readDnsName(packet: Buffer, offset: number): { name: string; nextOffset: number } {
  const labels: string[] = [];
  let cursor = offset;
  let jumped = false;
  let jumpReturnOffset = offset;
  let safety = 0;

  while (cursor < packet.length && safety < 64) {
    safety += 1;
    const len = packet[cursor];
    if (len === 0) {
      cursor += 1;
      break;
    }
    if ((len & 0xc0) === 0xc0) {
      if (cursor + 1 >= packet.length) break;
      const pointer = ((len & 0x3f) << 8) | packet[cursor + 1];
      if (!jumped) {
        jumpReturnOffset = cursor + 2;
        jumped = true;
      }
      cursor = pointer;
      continue;
    }
    cursor += 1;
    if (cursor + len > packet.length) break;
    labels.push(packet.subarray(cursor, cursor + len).toString('utf-8'));
    cursor += len;
  }

  return {
    name: labels.join('.').toLowerCase(),
    nextOffset: jumped ? jumpReturnOffset : cursor,
  };
}

function parseMdnsAetherResponse(packet: Buffer): { port?: number; hostname?: string; ips: string[] } | null {
  if (packet.length < 12) return null;
  const flags = packet.readUInt16BE(2);
  if ((flags & 0x8000) === 0) return null; // Not a DNS response

  const qdCount = packet.readUInt16BE(4);
  const totalRr =
    packet.readUInt16BE(6) + packet.readUInt16BE(8) + packet.readUInt16BE(10);
  let offset = 12;

  for (let i = 0; i < qdCount && offset < packet.length; i += 1) {
    const q = readDnsName(packet, offset);
    offset = q.nextOffset + 4;
  }

  let matchedService = false;
  let port: number | undefined;
  let hostname: string | undefined;
  const ips: string[] = [];

  for (let i = 0; i < totalRr && offset + 10 <= packet.length; i += 1) {
    const rr = readDnsName(packet, offset);
    offset = rr.nextOffset;
    if (offset + 10 > packet.length) break;
    const rrType = packet.readUInt16BE(offset);
    const rdLength = packet.readUInt16BE(offset + 8);
    const rdataStart = offset + 10;
    const rdataEnd = rdataStart + rdLength;
    if (rdataEnd > packet.length) break;

    if (rr.name.includes('_aether._tcp.local')) {
      matchedService = true;
      if (rrType === 33 && rdLength >= 6) {
        port = packet.readUInt16BE(rdataStart + 4);
        const target = readDnsName(packet, rdataStart + 6);
        hostname = target.name.replace(/\.local$/, '');
      }
    } else if (rrType === 1 && rdLength === 4) {
      ips.push(
        `${packet[rdataStart]}.${packet[rdataStart + 1]}.${packet[rdataStart + 2]}.${packet[rdataStart + 3]}`,
      );
    }

    offset = rdataEnd;
  }

  if (!matchedService) return null;
  return { port, hostname, ips };
}

export async function scanLanControlPlanes(): Promise<LanDiscoveredServer[]> {
  return new Promise((resolve) => {
    const discovered = new Map<string, LanDiscoveredServer>();
    const udpSock = dgram.createSocket({ type: 'udp4', reuseAddr: true });
    const mdnsSock = dgram.createSocket({ type: 'udp4', reuseAddr: true });
    let closed = false;

    const finish = () => {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      try {
        udpSock.close();
      } catch {
        // Ignore already-closed socket errors.
      }
      try {
        mdnsSock.close();
      } catch {
        // Ignore already-closed socket errors.
      }
      const items = Array.from(discovered.values()).sort((a, b) =>
        a.url.localeCompare(b.url),
      );
      resolve(items);
    };

    const timer = setTimeout(finish, SCAN_WINDOW_MS);

    udpSock.on('error', () => {
      // Non-fatal in sandboxed or interface-restricted networks.
    });

    udpSock.on('message', (msg, rinfo) => {
      try {
        const parsed = JSON.parse(msg.toString('utf-8')) as {
          service?: unknown;
          port?: unknown;
          hostname?: unknown;
        };
        if (parsed.service !== 'aether-control-plane') return;
        const port =
          typeof parsed.port === 'number' &&
          Number.isInteger(parsed.port) &&
          parsed.port >= 1 &&
          parsed.port <= 65535
            ? parsed.port
            : 8000;
        const ip = rinfo.address;
        if (!ip) return;
        const key = `${ip}:${port}`;
        discovered.set(key, {
          ip,
          port,
          url: `http://${ip}:${port}`,
          hostname: typeof parsed.hostname === 'string' ? parsed.hostname : undefined,
          source: 'udp',
        });
      } catch {
        // Ignore unrelated UDP packets.
      }
    });

    udpSock.bind(0, '0.0.0.0', () => {
      try {
        udpSock.setBroadcast(true);
        const targets = collectBroadcastTargets();
        for (const target of targets) {
          udpSock.send(DISCOVERY_PROBE, DISCOVERY_PORT, target);
        }
      } catch {
        // Ignore broadcast send failure on restricted interfaces.
      }
    });

    mdnsSock.on('error', () => {
      // Optional mDNS socket; ignore unsupported multicast environments.
    });
    mdnsSock.on('message', (msg, rinfo) => {
      const parsed = parseMdnsAetherResponse(msg);
      if (!parsed) return;
      const port = parsed.port && parsed.port >= 1 && parsed.port <= 65535 ? parsed.port : 8000;
      const ip = parsed.ips[0] || rinfo.address;
      if (!ip) return;
      const key = `${ip}:${port}`;
      if (!discovered.has(key)) {
        discovered.set(key, {
          ip,
          port,
          url: `http://${ip}:${port}`,
          hostname: parsed.hostname,
          source: 'mdns',
        });
      }
    });
    mdnsSock.bind(0, '0.0.0.0', () => {
      try {
        const query = buildMdnsPtrQuery('_aether._tcp.local.');
        mdnsSock.send(query, MDNS_PORT, MDNS_ADDR);
      } catch {
        // Ignore mDNS send failures cleanly.
      }
    });
  });
}
