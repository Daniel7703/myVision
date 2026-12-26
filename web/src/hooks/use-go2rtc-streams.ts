import { useMemo } from "react";
import useSWR from "swr";

type Go2rtcStreamsResponse = Record<string, unknown>;

/**
 * Stream names currently served by go2rtc.
 *
 * config.go2rtc.streams only lists streams defined in config.yml, while
 * go2rtc can also serve streams loaded from its own config or added at
 * runtime. Returns undefined until the list has loaded.
 */
export default function useGo2rtcStreams() {
  const { data } = useSWR<Go2rtcStreamsResponse>("go2rtc/streams", {
    revalidateOnFocus: false,
    revalidateOnReconnect: false,
    dedupingInterval: 60000,
  });

  return useMemo(() => (data ? Object.keys(data) : undefined), [data]);
}
