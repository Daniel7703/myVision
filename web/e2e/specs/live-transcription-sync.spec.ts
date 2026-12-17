import { test, expect, type FrigateApp } from "../fixtures/frigate-test";

const CONFIG = {
  go2rtc: {
    streams: {
      front_door:
        "ffmpeg:/config/.local_video_loop/front_door/loop.ffconcat#video=copy#audio=copy",
    },
    webrtc: { candidates: [], ice_servers: [] },
  },
  cameras: {
    front_door: {
      audio: { enabled: true, enabled_in_config: true },
      audio_transcription: { enabled: true, enabled_in_config: true },
      ffmpeg: {
        inputs: [
          {
            path: "/config/.local_video_loop/front_door/loop.ffconcat",
            input_args: "-f concat -safe 0 -re",
            roles: ["detect", "record"],
          },
          {
            path: "rtsp://127.0.0.1:8554/front_door",
            input_args: "preset-rtsp-restream",
            roles: ["audio"],
          },
        ],
      },
    },
  },
};

async function installFakeVideoClock(frigateApp: FrigateApp) {
  await frigateApp.page.addInitScript(() => {
    const state = { time: 0, reads: 0 };
    const owner = window as unknown as {
      __setFakeVideoTime: (value: number) => void;
      __getFakeVideoClockReads: () => number;
    };
    owner.__setFakeVideoTime = (value: number) => {
      state.time = value;
    };
    owner.__getFakeVideoClockReads = () => state.reads;

    const proto = HTMLVideoElement.prototype;

    Object.defineProperty(proto, "readyState", {
      configurable: true,
      get: () => 4,
    });
    Object.defineProperty(proto, "videoWidth", {
      configurable: true,
      get: () => 1280,
    });
    Object.defineProperty(proto, "videoHeight", {
      configurable: true,
      get: () => 720,
    });
    Object.defineProperty(proto, "paused", {
      configurable: true,
      get: () => false,
    });
    Object.defineProperty(proto, "ended", {
      configurable: true,
      get: () => false,
    });
    Object.defineProperty(proto, "currentTime", {
      configurable: true,
      get: () => {
        state.reads += 1;
        return state.time;
      },
      set: (value: number) => {
        state.time = value;
      },
    });
    Object.defineProperty(proto, "playbackRate", {
      configurable: true,
      get: () => 1,
      set: () => {},
    });
    Object.defineProperty(proto, "buffered", {
      configurable: true,
      get: () => ({
        length: 1,
        start: () => 0,
        end: () => state.time + 0.75,
      }),
    });

    proto.play = () => Promise.resolve();
    proto.pause = () => {};
  });
}

async function setFakeVideoTime(frigateApp: FrigateApp, value: number) {
  await frigateApp.page.evaluate((time) => {
    const owner = window as unknown as {
      __setFakeVideoTime: (value: number) => void;
    };
    owner.__setFakeVideoTime(time);
  }, value);
}

async function waitForClockTick(frigateApp: FrigateApp) {
  const before = await frigateApp.page.evaluate(() => {
    const owner = window as unknown as {
      __getFakeVideoClockReads: () => number;
    };
    return owner.__getFakeVideoClockReads();
  });

  await expect
    .poll(
      () =>
        frigateApp.page.evaluate(() => {
          const owner = window as unknown as {
            __getFakeVideoClockReads: () => number;
          };
          return owner.__getFakeVideoClockReads();
        }),
      { timeout: 3_000 },
    )
    .toBeGreaterThan(before + 1);
}

async function openLiveWithTranscription(frigateApp: FrigateApp) {
  const page = frigateApp.page;
  await installFakeVideoClock(frigateApp);
  await frigateApp.installDefaults({ config: CONFIG });

  await page.routeWebSocket("**/live/mse/api/ws**", (ws) => {
    ws.onMessage((message) => {
      const payload = JSON.parse(message.toString());
      if (payload.type !== "mse") {
        return;
      }
      ws.send(
        JSON.stringify({
          type: "mse",
          value: 'video/mp4; codecs="avc1.640029, mp4a.40.2"',
        }),
      );
    });
  });

  await page.route("**/api/go2rtc/streams/front_door**", (route) =>
    route.fulfill({
      json: {
        producers: [
          { medias: ["video, recvonly, H264", "audio, recvonly, AAC"] },
        ],
        consumers: [],
      },
    }),
  );

  await frigateApp.goto("/#front_door");
  await expect(page.getByRole("button", { name: "Go back" })).toBeVisible({
    timeout: 10_000,
  });

  frigateApp.ws.sendCameraActivity({
    front_door: {
      config: {
        enabled: true,
        detect: true,
        record: true,
        snapshots: true,
        audio: true,
        audio_transcription: true,
        notifications: false,
        notifications_suspended: 0,
        autotracking: false,
        alerts: true,
        detections: true,
        object_descriptions: false,
        review_descriptions: false,
      },
      motion: false,
      objects: [],
      audio_detections: [],
    },
  });

  await expect(
    page.getByRole("button", { name: "Disable Live Audio Transcription" }),
  ).toBeVisible({ timeout: 10_000 });
  return page;
}

test.describe("Live transcription playback sync @medium @mobile", () => {
  test("captions wait for video progress and clear on reset", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop playback clock harness");
    const page = await openLiveWithTranscription(frigateApp);
    const captions = page.getByRole("status", { name: "Live captions" });
    await waitForClockTick(frigateApp);

    const timestamp = Date.now() / 1000 + 1;
    frigateApp.ws.send(
      "front_door/audio/transcription",
      JSON.stringify({
        version: 1,
        utterance_id: "u1",
        seq: 0,
        mode: "cumulative",
        text: "ahead caption",
        timestamp,
      }),
    );

    await setFakeVideoTime(frigateApp, 0.5);
    await waitForClockTick(frigateApp);
    await expect(captions).toHaveCount(0);

    await setFakeVideoTime(frigateApp, 1.0);
    await expect(captions).toBeVisible({ timeout: 5_000 });
    await expect(captions).toHaveText("ahead caption");

    frigateApp.ws.send(
      "front_door/audio/transcription",
      JSON.stringify({
        version: 1,
        utterance_id: "u1",
        seq: 1,
        mode: "clear",
        text: "",
        timestamp: Date.now() / 1000,
      }),
    );
    await expect(captions).toHaveCount(0);

    frigateApp.ws.send(
      "front_door/audio/transcription",
      JSON.stringify({
        version: 1,
        utterance_id: "u2",
        seq: 0,
        mode: "cumulative",
        text: "second caption",
        timestamp: Date.now() / 1000 + 1,
      }),
    );
    await waitForClockTick(frigateApp);
    await setFakeVideoTime(frigateApp, 2.0);
    await expect(captions).toHaveText("second caption", { timeout: 5_000 });

    // A backward time jump models a player reconnect/timebase reset.
    await setFakeVideoTime(frigateApp, 0);
    await expect(captions).toHaveCount(0, { timeout: 5_000 });
  });
});
