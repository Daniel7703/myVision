import { createContext } from "react";

type WsSubscribeRequestLike = {
  subscription_id: string;
  scope: {
    cameras?: string[];
    sites?: string[];
    topics?: string[];
  };
  cursor?: number;
};

export type Update = {
  topic: string;
  payload: unknown;
  retain: boolean;
};

export type WsSend = (update: Update) => void;

export const WsSendContext = createContext<WsSend | null>(null);

export type WsSubscriptionControl = {
  subscribe: (request: WsSubscribeRequestLike) => void;
  unsubscribe: (subscriptionId: string) => void;
};

export const WsSubscriptionContext =
  createContext<WsSubscriptionControl | null>(null);
