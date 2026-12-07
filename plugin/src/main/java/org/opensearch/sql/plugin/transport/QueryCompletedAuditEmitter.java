/*
 * Copyright OpenSearch Contributors
 * SPDX-License-Identifier: Apache-2.0
 */

package org.opensearch.sql.plugin.transport;

import java.util.Deque;
import java.util.concurrent.ConcurrentLinkedDeque;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.opensearch.cluster.service.ClusterService;
import org.opensearch.security.auditlog.AuditLog;
import org.opensearch.security.auditlog.AuditLog.Origin;
import org.opensearch.security.auditlog.impl.AuditCategory;
import org.opensearch.security.auditlog.impl.AuditMessage;
import org.opensearch.wlm.WorkloadGroupActionNotifier;

/**
 * Writes exactly one {@code QUERY_COMPLETED} audit record per PPL query, in the shape agreed in the
 * design review. Referenced only through {@link QueryAuditEmitter}, so it is loaded only when the
 * security plugin is present; otherwise the query runs and no record is written.
 *
 * <p>Classification of a failure's {@code type}/{@code source} is structural -- it reads exception
 * class identity, the task's cancellation reason prefix, and the core workload-management notifier,
 * never the free-text message (the message is carried whole but never parsed). The order follows
 * the design's section 7.1: timeout, then workload management, then the cancel API, then unknown.
 *
 * <p>The record is submitted through {@code AuditLog.logRequestAudit}, which drops it when the
 * {@code QUERY_COMPLETED} category is disabled and otherwise stamps the same {@code
 * audit_request_id} as the arrival record before routing. Any failure here is swallowed: it must
 * never fail the query.
 */
public final class QueryCompletedAuditEmitter implements QueryAuditEmitter, AutoCloseable {

  private static final Logger LOG = LogManager.getLogger(QueryCompletedAuditEmitter.class);

  private static final String PPL_PATH = "/_plugins/_ppl";
  private static final String POST = "POST";
  private static final int FORMAT_VERSION = 5;
  private static final String TIMEOUT_REASON_PREFIX = "Query execution timed out after ";
  private static final int WLM_BUFFER_CAP = 128;

  private final AuditLog auditLog;
  private final ClusterService clusterService;
  private final WorkloadGroupActionNotifier notifier;

  /** Recent workload-management actions, newest last; bounded. POC correlation, see class notes. */
  private final Deque<TimedAction> recentWlmActions = new ConcurrentLinkedDeque<>();

  private final java.util.function.Consumer<WorkloadGroupActionNotifier.Action> wlmListener =
      this::onWlmAction;

  private record TimedAction(long nanoTime, WorkloadGroupActionNotifier.Action action) {}

  public QueryCompletedAuditEmitter(
      AuditLog auditLog, ClusterService clusterService, WorkloadGroupActionNotifier notifier) {
    this.auditLog = auditLog;
    this.clusterService = clusterService;
    this.notifier = notifier;
    if (notifier != null) {
      notifier.addListener(wlmListener);
    }
  }

  private void onWlmAction(WorkloadGroupActionNotifier.Action action) {
    recentWlmActions.addLast(new TimedAction(System.nanoTime(), action));
    while (recentWlmActions.size() > WLM_BUFFER_CAP) {
      recentWlmActions.pollFirst();
    }
  }

  @Override
  public void emitQueryCompleted(
      PPLQueryTask task,
      String queryText,
      String userInfo,
      String workloadGroupId,
      long durationMillis,
      Throwable failure) {
    try {
      AuditMessage msg =
          new AuditMessage(AuditCategory.QUERY_COMPLETED, clusterService, Origin.REST, null);
      msg.setFormatVersion(FORMAT_VERSION);
      msg.addPath(PPL_PATH);
      msg.addRestMethod(POST);
      String user = effectiveUser(userInfo);
      if (user != null) {
        msg.addEffectiveUser(user);
      }
      if (queryText != null) {
        msg.addUnescapedJsonToRequestBody(queryText);
      }
      msg.addRequestDurationMillis(Math.max(0L, durationMillis));

      if (failure == null) {
        msg.addRequestResult("success");
        // audit_wlm carries only the client-asserted group on a query WLM did not act on.
        if (workloadGroupId != null) {
          msg.addQueryCompletionWlm(workloadGroupId, null, null, null, null, null);
        }
        LOG.info("QUERY_COMPLETED: result=success durationMillis={}", durationMillis);
      } else {
        msg.addRequestResult("failure");
        classifyAndFill(msg, task, failure, workloadGroupId, durationMillis);
      }
      auditLog.logRequestAudit(msg);
    } catch (Throwable t) {
      // Never fail or slow the user's query because of the audit write.
      LOG.warn("Failed to emit QUERY_COMPLETED audit record", t);
    }
  }

  /** Decides type/source structurally (section 7.1 order) and fills the nested objects. */
  private void classifyAndFill(
      AuditMessage msg,
      PPLQueryTask task,
      Throwable failure,
      String workloadGroupId,
      long durationMillis) {
    String reason = task == null ? null : task.getReasonCancelled();
    boolean timedOut =
        (reason != null && reason.startsWith(TIMEOUT_REASON_PREFIX))
            || hasCause(failure, "QueryTimeoutException")
            || hasCause(failure, "OpenSearchTimeoutException");
    long windowStartNanos = System.nanoTime() - (durationMillis + 2000L) * 1_000_000L;
    WorkloadGroupActionNotifier.Action rejected =
        findRecent(WorkloadGroupActionNotifier.Kind.REJECTED, windowStartNanos, workloadGroupId);
    WorkloadGroupActionNotifier.Action cancelled =
        findRecent(WorkloadGroupActionNotifier.Kind.CANCELLED, windowStartNanos, workloadGroupId);
    boolean rejectedExc = hasCause(failure, "OpenSearchRejectedExecutionException");
    boolean cancelledExc = hasCause(failure, "TaskCancelledException");
    boolean securityExc = hasCause(failure, "OpenSearchSecurityException");
    String message = rootMessage(failure);

    String type;
    String source;
    String signal;
    WorkloadGroupActionNotifier.Action wlmAction = null;

    if (timedOut) {
      type = "cancelled";
      source = "timeout";
      signal =
          reason != null && reason.startsWith(TIMEOUT_REASON_PREFIX)
              ? "task reason prefix"
              : "QueryTimeoutException";
      if (reason != null && reason.startsWith(TIMEOUT_REASON_PREFIX)) {
        message = reason;
      }
    } else if (rejectedExc && rejected != null) {
      type = "rejected";
      source = "wlm";
      signal = "OpenSearchRejectedExecutionException + notifier REJECTED";
      wlmAction = rejected;
    } else if (cancelledExc && cancelled != null) {
      type = "cancelled";
      source = "wlm";
      signal = "TaskCancelledException + notifier CANCELLED";
      wlmAction = cancelled;
    } else if (securityExc) {
      type = "denied";
      source = "security";
      signal = "OpenSearchSecurityException";
    } else if (reason != null) {
      type = "cancelled";
      source = "cancel_api";
      signal = "task cancellation reason";
      message = reason;
    } else if (cancelledExc) {
      type = "cancelled";
      source = "unknown";
      signal = "TaskCancelledException, no reason/notifier";
      message = null;
    } else {
      type = "error";
      source = "engine";
      signal = "engine exception " + (failure == null ? "null" : failure.getClass().getName());
    }

    msg.addFailureDetails(type, source, message);
    fillWlm(msg, wlmAction, workloadGroupId);
    LOG.info(
        "QUERY_COMPLETED: result=failure type={} source={} signal=[{}] excClass={}"
            + " durationMillis={}",
        type,
        source,
        signal,
        failure == null ? "null" : failure.getClass().getName(),
        durationMillis);
  }

  private void fillWlm(
      AuditMessage msg, WorkloadGroupActionNotifier.Action action, String headerGroupId) {
    if (action != null) {
      String groupId = action.workloadGroupId() != null ? action.workloadGroupId() : headerGroupId;
      // Core now carries the configured limit, and on a cancel the resiliency mode, resource type,
      // enforced threshold and usage as well, so all five fill on both a reject and a cancel.
      Double limit = action.resourceLimit() > 0d ? action.resourceLimit() : null;
      Double threshold = action.threshold() > 0d ? action.threshold() : null;
      Double usage = action.observedUsage() > 0d ? action.observedUsage() : null;
      msg.addQueryCompletionWlm(
          groupId, action.resiliencyMode(), action.resourceType(), limit, threshold, usage);
    } else if (headerGroupId != null) {
      msg.addQueryCompletionWlm(headerGroupId, null, null, null, null, null);
    }
  }

  private WorkloadGroupActionNotifier.Action findRecent(
      WorkloadGroupActionNotifier.Kind kind, long sinceNanos, String workloadGroupId) {
    java.util.Iterator<TimedAction> it = recentWlmActions.descendingIterator();
    while (it.hasNext()) {
      TimedAction ta = it.next();
      if (ta.nanoTime() < sinceNanos) {
        break;
      }
      // Match on the query's own workload group id as well as the kind + time window, so a
      // concurrent action in a DIFFERENT group is not misattributed to this query. Mirrors the
      // filter's QueryCompletionWlmTracker.findSince. A null group id (no header) matches any.
      if (ta.action().kind() == kind
          && (workloadGroupId == null || workloadGroupId.equals(ta.action().workloadGroupId()))) {
        return ta.action();
      }
    }
    return null;
  }

  private static boolean hasCause(Throwable t, String simpleClassName) {
    int guard = 0;
    for (Throwable c = t; c != null && guard < 50; c = c.getCause(), guard++) {
      String name = c.getClass().getName();
      if (name.equals(simpleClassName) || name.endsWith("." + simpleClassName)) {
        return true;
      }
      if (c.getCause() == c) {
        break;
      }
    }
    return false;
  }

  private static String rootMessage(Throwable t) {
    Throwable c = t;
    int guard = 0;
    while (c != null && c.getCause() != null && c.getCause() != c && guard < 50) {
      c = c.getCause();
      guard++;
    }
    return c == null ? null : c.getMessage();
  }

  /** The security user-info transient is {@code name|backendroles|roles|...}; take the name. */
  private static String effectiveUser(String userInfo) {
    if (userInfo == null || userInfo.isEmpty()) {
      return null;
    }
    int bar = userInfo.indexOf('|');
    return bar >= 0 ? userInfo.substring(0, bar) : userInfo;
  }

  @Override
  public void close() {
    if (notifier != null) {
      notifier.removeListener(wlmListener);
    }
  }
}
