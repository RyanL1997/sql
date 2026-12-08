/*
 * Copyright OpenSearch Contributors
 * SPDX-License-Identifier: Apache-2.0
 */

package org.opensearch.sql.plugin.transport;

/**
 * Emits one {@code QUERY_COMPLETED} audit record when a PPL query finishes. The implementation
 * ({@link QueryCompletedAuditEmitter}) reaches the security plugin's audit log, so it is referenced
 * only through this interface: when the security plugin is absent the implementation class is never
 * loaded, the holder stays empty, and the query runs with no record written.
 *
 * <p>Carries no security-plugin types, so {@link TransportPPLQueryAction} can call it without a
 * hard dependency on the (optional) security plugin.
 */
public interface QueryAuditEmitter {

  /**
   * Builds and submits the completion record. Must never throw: a failure here must not fail or
   * slow the user's query.
   *
   * @param task the finished PPL query task, used only to read a cancellation reason and the task
   *     id
   * @param queryText the query as written
   * @param userInfo the security {@code _opendistro_security_user_info} string, or null when
   *     unsecured
   * @param workloadGroupId the client-asserted workload group header value, or null
   * @param durationMillis execution time measured across the transport action
   * @param failure the terminal exception, or null on success
   */
  void emitQueryCompleted(
      PPLQueryTask task,
      String queryText,
      String userInfo,
      String workloadGroupId,
      long durationMillis,
      Throwable failure);
}
