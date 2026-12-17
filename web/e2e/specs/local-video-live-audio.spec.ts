import { test, expect } from "../fixtures/frigate-test";

const LOCAL_VIDEO_CONFIG = {
  go2rtc: {
    streams: {
      front_door:
        "ffmpeg:/config/.local_video_loop/front_door/loop.ffconcat#video=copy#audio=copy",
    },
    webrtc: { candidates: [], ice_servers: [] },
  },
  cameras: {
    front_door: {
      audio: { enabled_in_config: true },
      audio_transcription: { enabled_in_config: true },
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

test.describe("Local video live audio and transcription @medium @mobile", () => {
  test("go2rtc restream exposes audio toggle and live transcription controls", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.installDefaults({ config: LOCAL_VIDEO_CONFIG });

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
            {
              medias: ["video, recvonly, H264", "audio, recvonly, AAC"],
            },
          ],
          consumers: [],
        },
      }),
    );

    await frigateApp.goto("/#front_door");
    await expect(page.getByRole("button", { name: "Go back" })).toBeVisible({
      timeout: 10_000,
    });

    const audioToggle = page.getByRole("button", {
      name: "Enable Camera Audio",
    });
    await expect(audioToggle).toBeVisible({ timeout: 10_000 });
    await audioToggle.click();
    await expect(
      page.getByRole("button", { name: "Disable Camera Audio" }),
    ).toBeVisible();

    if (frigateApp.isDesktop) {
      await expect(
        page.getByRole("button", { name: "Enable Live Audio Transcription" }),
      ).toBeVisible();
    }
  });
});
