/*
 * Copyright OpenSearch Contributors
 * SPDX-License-Identifier: Apache-2.0
 */

package org.opensearch.sql.plugin.transport;

/**
 * Holds the one {@link QueryAuditEmitter} for the node, set from {@code SQLPlugin.createComponents}
 * when the security plugin is installed and left null otherwise. {@link TransportPPLQueryAction} is
 * built by Guice and cannot be handed the emitter directly, so it reads it here -- the same static
 * holder pattern the plugin already uses for the analytics executor.
 */
public final class QueryCompletedAuditEmitterHolder {

  private static volatile QueryAuditEmitter emitter;

  private QueryCompletedAuditEmitterHolder() {}

  public static void set(QueryAuditEmitter value) {
    emitter = value;
  }

  public static QueryAuditEmitter get() {
    return emitter;
  }
}
