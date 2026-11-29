import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TrackList } from "@/components/music";
import { ApiError, setTransport } from "@/lib/api";
import { queryClient } from "@/lib/queries";
import type { PlayerInfo, Track } from "@/lib/types";
import { BROWSER, echoIdle, showing, usePlayer } from "./player";
import { useToasts } from "./toast";
import { useUi } from "./ui";

vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn() }));

const song = (n: number): Track => ({
  video_id: `vid${String(n).padStart(8, "0")}`,
  title: `Song ${n}`,
  artist: "Artist",
  duration: 200,
});
const now = Date.now() / 1000;
const INFO: PlayerInfo = {
  actions: true,
  experimental_skip: false,
  signed_in: false,
  echos: [
    {
      id: "LIVINGROOM01",
      name: "Living room",
      playing: true,
      current: song(9),
      updated: now,
      position_ms: 1000,
    },
    {
      id: "BEDROOM00001",
      name: "Bedroom",
      playing: false,
      current: null,
      updated: now - 9e5,
      position_ms: 0,
    },
  ],
};

let calls: { method: string; path: string; body: unknown }[] = [];
beforeEach(() => {
  calls = [];
  setTransport(async (method, path, body) => {
    calls.push({ method, path, body });
    const b = body as { device?: string; mode?: string };
    if (path === "/api/play/echo" && b.device === "GONE00000001")
      throw new ApiError("unknown Echo", 404);
    if (path === "/api/play/echo" && b.device === "BEDROOM00001")
      return { placed: 1, ready: true, note: "Ready." };
    if (path === "/api/play/echo" && b.mode === "radio") return { placed: 1, undo: true };
    if (path === "/api/play/undo") return { note: "Put back what was up next." };
    if (path === "/api/play/stream-link") return { demo: true };
    if (path.startsWith("/api/browse/tracks")) return { title: "", tracks: [] };
    return { status: "ok", note: "Plays after the current song." };
  });
  usePlayer.setState({ info: INFO, target: BROWSER, favourite: null, queue: [], index: -1 });
  useToasts.setState({ toasts: [] });
  useUi.setState({ sheet: null });
});
afterEach(() => setTransport(null));

const lastToast = () => useToasts.getState().toasts.at(-1);

describe("player", () => {
  it("remembers the favourite device", () => {
    usePlayer.getState().setFavourite("LIVINGROOM01");
    expect(JSON.parse(localStorage.getItem("et.favourite") ?? "null")).toBe("LIVINGROOM01");
    expect(localStorage.getItem("et.welcomed")).toBe("true");
  });

  it("plays in the browser, then queues next and at the end", async () => {
    const p = usePlayer.getState();
    await p.play([song(1), song(2), song(3)], "Playlist: x");
    expect(usePlayer.getState().index).toBe(0);
    expect(calls.some((c) => c.path === "/api/play/played")).toBe(true);
    await p.enqueue([song(7)], "next", "x");
    await p.enqueue([song(8)], "queue", "x");
    expect(usePlayer.getState().queue.map((t) => t.title)).toEqual([
      "Song 1",
      "Song 7",
      "Song 2",
      "Song 3",
      "Song 8",
    ]);
    p.removeAt(1);
    expect(usePlayer.getState().queue.map((t) => t.title)[1]).toBe("Song 2");
  });

  it("queues on an Echo and says when it plays", async () => {
    usePlayer.setState({ target: "LIVINGROOM01" });
    await usePlayer.getState().play([song(1)], "Search: x");
    const call = calls.find((c) => c.path === "/api/play/echo");
    expect(call?.body).toMatchObject({ device: "LIVINGROOM01", mode: "now" });
    expect(lastToast()?.text).toContain("queued on Living room · plays after “Song 9”");
  });

  it("gets a pick ready on an idle Echo and says how to start it", async () => {
    usePlayer.setState({ target: "BEDROOM00001" });
    await usePlayer.getState().enqueue([song(1)], "next", "x");
    const t = lastToast();
    expect(t?.tone).toBe("success");
    expect(t?.text).toContain("ready on Bedroom");
    expect(t?.text).toContain("Alexa, ask my tunes to continue");
  });

  it("plays with radio on an Echo, and can undo it", async () => {
    usePlayer.setState({ target: "LIVINGROOM01" });
    await usePlayer.getState().playRadio(song(1));
    const call = calls.find((c) => c.path === "/api/play/echo");
    expect(call?.body).toMatchObject({ device: "LIVINGROOM01", mode: "radio" });
    const t = lastToast();
    expect(t?.text).toContain("then radio based on it");
    expect(t?.action?.label).toBe("Undo");
    t?.action?.run();
    await vi.waitFor(() => expect(lastToast()?.text).toBe("Put back what was up next."));
    expect(calls.at(-1)).toMatchObject({
      path: "/api/play/undo",
      body: { device: "LIVINGROOM01" },
    });
  });

  it("clears an Echo", async () => {
    usePlayer.setState({ target: "LIVINGROOM01" });
    await usePlayer.getState().clearEcho();
    expect(calls.at(-1)).toMatchObject({
      path: "/api/play/clear",
      body: { device: "LIVINGROOM01" },
    });
  });

  it("refreshes the Echo's now playing and up next right after a change", async () => {
    // Live test: the bar and Up Next kept the old song for up to 5 s (the next poll).
    usePlayer.setState({ target: "LIVINGROOM01" });
    const spy = vi.spyOn(queryClient, "invalidateQueries");
    const refreshed = () => spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    await usePlayer.getState().playRadio(song(1));
    expect(refreshed()).toEqual(['["player"]', '["now"]']);
    spy.mockClear();
    await usePlayer.getState().clearEcho();
    expect(refreshed()).toEqual(['["player"]', '["now"]']);
    spy.mockClear();
    await usePlayer.getState().enqueue([song(2)], "queue", "x");
    expect(refreshed()).toEqual(['["player"]', '["now"]']);
    spy.mockRestore();
  });

  it("offers to play here when the server doesn't know the Echo", async () => {
    usePlayer.setState({ target: "GONE00000001" });
    await usePlayer.getState().enqueue([song(1)], "next", "x");
    const t = lastToast();
    expect(t?.tone).toBe("error");
    expect(t?.action?.label).toBe("Play here instead");
    t?.action?.run();
    expect(usePlayer.getState().target).toBe(BROWSER);
  });

  it("refuses actions without a dashboard password, and says why", async () => {
    usePlayer.setState({ info: { ...INFO, actions: false } });
    await usePlayer.getState().play([song(1)], "x");
    expect(calls).toEqual([]);
    expect(lastToast()?.text).toContain("dashboard password");
  });

  it("shows the target Echo's song and knows idle Echos", () => {
    usePlayer.setState({ target: "LIVINGROOM01" });
    const s = showing(usePlayer.getState());
    expect(s.onEcho && s.track?.title).toBe("Song 9");
    expect(echoIdle(INFO.echos[1])).toBe(true);
    expect(echoIdle(INFO.echos[0])).toBe(false);
  });

  it("explains Echo playback the first time an Echo is chosen", () => {
    usePlayer.getState().setTarget("LIVINGROOM01");
    expect(useUi.getState().sheet).toBe("echoTip");
  });
});

describe("song rows", () => {
  it("say where they play, and are off without a password", () => {
    usePlayer.setState({ target: "LIVINGROOM01" });
    const { unmount } = render(<TrackList tracks={[song(1)]} source="x" />);
    expect(screen.getByRole("button", { name: "Play next Song 1 by Artist" })).toBeEnabled();
    expect(
      screen.getByRole("button", {
        name: "Play “Song 1” next, then radio based on it instead of what's up next",
      }),
    ).toBeEnabled();
    unmount();
    usePlayer.setState({ target: BROWSER, info: { ...INFO, actions: false } });
    render(<TrackList tracks={[song(1)]} source="x" />);
    expect(screen.getByRole("button", { name: "Play Song 1 by Artist" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "More for Song 1" })).toBeInTheDocument();
  });
});
