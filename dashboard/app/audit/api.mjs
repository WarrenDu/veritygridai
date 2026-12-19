import { gatewayRequest } from "../gateway.mjs";

const pageSize = 20;

export async function readAuditPage(session, afterSequence = 0, event = "") {
  const records = await gatewayRequest(session, "audit/records", {
    query: { limit: pageSize + 1, after_sequence: afterSequence, ...(event ? { event } : {}) },
  });
  return {
    records: records.slice(0, pageSize),
    nextCursor: records.length > pageSize ? records[pageSize - 1].sequence : null,
  };
}

export function verifyAuditChain(session, { includeCheckpoint = false } = {}) {
  return gatewayRequest(session, "audit/verify", {
    query: includeCheckpoint ? { include_checkpoint: true } : {},
  });
}
