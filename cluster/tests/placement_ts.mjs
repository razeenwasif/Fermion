// Runs src/lib/placement.ts on cases from stdin (JSON) for test_placement_parity.py.
import { place, reserve } from '../../src/lib/placement.ts';

let input = '';
for await (const chunk of process.stdin) input += chunk;
const out = JSON.parse(input).map(({ spec, nodes, reserved, now, only }) => {
  const r = {};
  for (const [node, items] of Object.entries(reserved)) for (const [name, gb, cpus, ends, ram] of items) reserve(r, node, name, gb, cpus, ends, ram ?? 0);
  return place(spec, nodes, r, now, only ?? null);
});
process.stdout.write(JSON.stringify(out));
