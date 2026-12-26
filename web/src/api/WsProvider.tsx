import { baseUrl } from "./baseUrl";
import { ReactNode, useCallback, useEffect, useMemo, useRef } from "react";
import { WsSendContext, WsSubscriptionContext } from "./wsContext";
import type { Update, WsSubscriptionControl } from "./wsContext";
import type { WsSubscribeRequest } from "@/utils/wsSubscriptionProtocol";
import {
  getSubscriptionCursor,
  invalidateCameraActivityCache,
  processWsMessage,
  resetWsStore,
} from "./ws";

export function WsProvider({ children }: { children: ReactNode }) {
  const wsUrl = `${baseUrl.replace(/^http/, "ws")}ws`;
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttempt = useRef(0);
  const unmounted = useRef(false);
  const pendingSends = useRef<Map<string, unknown>>(new Map());
  const subscriptionWsRef = useRef<WebSocket | null>(null);
  const subscriptionReconnectTimer = useRef<ReturnType<
    typeof setTimeout
  > | null>(null);
  const subscriptionReconnectAttempt = useRef(0);
  const activeSubscriptions = useRef<Map<string, WsSubscribeRequest>>(
    new Map(),
  );

  const sendJsonMessage = useCallback((msg: unknown) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(msg));
    } else if (msg && typeof msg === "object" && "topic" in msg) {
      // Sends issued before the socket reaches OPEN (or during a reconnect
      // window) are buffered here and flushed in onopen
      pendingSends.current.set(String((msg as { topic: unknown }).topic), msg);
    }
  }, []);

  const subscriptionMessage = useCallback((request: WsSubscribeRequest) => {
    const cursor =
      getSubscriptionCursor(request.subscription_id) ?? request.cursor;
    return {
      type: "subscribe",
      subscription_id: request.subscription_id,
      scope: request.scope,
      ...(cursor !== undefined ? { cursor } : {}),
    };
  }, []);

  const sendSubscriptionRequest = useCallback(
    (request: WsSubscribeRequest) => {
      const socket = subscriptionWsRef.current;
      if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify(subscriptionMessage(request)));
      }
    },
    [subscriptionMessage],
  );

  useEffect(() => {
    unmounted.current = false;
    const queue = pendingSends.current;
    const subscriptions = activeSubscriptions.current;

    function connect() {
      if (unmounted.current) return;

      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        reconnectAttempt.current = 0;
        // events may have been missed while disconnected — the snapshot
        // requested below must fully apply even if byte-identical
        invalidateCameraActivityCache();
        ws.send(
          JSON.stringify({ topic: "onConnect", message: "", retain: false }),
        );
        for (const queued of queue.values()) {
          ws.send(JSON.stringify(queued));
        }
        queue.clear();
      };

      ws.onmessage = (event: MessageEvent) => {
        processWsMessage(event.data as string);
      };

      ws.onclose = () => {
        if (unmounted.current) return;
        const delay = Math.min(1000 * 2 ** reconnectAttempt.current, 30000);
        reconnectAttempt.current++;
        reconnectTimer.current = setTimeout(connect, delay);
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    function connectSubscriptions() {
      if (unmounted.current) return;

      const ws = new WebSocket(wsUrl);
      subscriptionWsRef.current = ws;

      ws.onopen = () => {
        subscriptionReconnectAttempt.current = 0;
        for (const request of activeSubscriptions.current.values()) {
          ws.send(JSON.stringify(subscriptionMessage(request)));
        }
      };

      ws.onmessage = (event: MessageEvent) => {
        processWsMessage(event.data as string);
      };

      ws.onclose = () => {
        if (unmounted.current) return;
        const delay = Math.min(
          1000 * 2 ** subscriptionReconnectAttempt.current,
          30000,
        );
        subscriptionReconnectAttempt.current++;
        subscriptionReconnectTimer.current = setTimeout(
          connectSubscriptions,
          delay,
        );
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    connect();
    connectSubscriptions();

    return () => {
      unmounted.current = true;
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
      }
      if (subscriptionReconnectTimer.current) {
        clearTimeout(subscriptionReconnectTimer.current);
      }
      const ws = wsRef.current;
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.close();
      }
      const subscriptionWs = subscriptionWsRef.current;
      if (subscriptionWs) {
        subscriptionWs.onopen = null;
        subscriptionWs.onmessage = null;
        subscriptionWs.onclose = null;
        subscriptionWs.onerror = null;
        subscriptionWs.close();
      }
      subscriptions.clear();
      queue.clear();
      resetWsStore();
    };
  }, [wsUrl, subscriptionMessage]);

  const send = useCallback(
    (message: Update) => {
      sendJsonMessage({
        topic: message.topic,
        payload: message.payload,
        retain: message.retain,
      });
    },
    [sendJsonMessage],
  );

  const subscriptionControl = useMemo<WsSubscriptionControl>(
    () => ({
      subscribe: (request) => {
        activeSubscriptions.current.set(request.subscription_id, request);
        sendSubscriptionRequest(request);
      },
      unsubscribe: (subscriptionId) => {
        activeSubscriptions.current.delete(subscriptionId);
        const socket = subscriptionWsRef.current;
        if (socket?.readyState === WebSocket.OPEN) {
          socket.send(
            JSON.stringify({
              type: "unsubscribe",
              subscription_id: subscriptionId,
            }),
          );
        }
      },
    }),
    [sendSubscriptionRequest],
  );

  return (
    <WsSendContext.Provider value={send}>
      <WsSubscriptionContext.Provider value={subscriptionControl}>
        {children}
      </WsSubscriptionContext.Provider>
    </WsSendContext.Provider>
  );
}
