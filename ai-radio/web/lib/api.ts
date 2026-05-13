// lib/api.ts

const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000').replace(/\/+$/, '') + '/api';

async function fetcher(endpoint: string, options: RequestInit = {}) {
  const res = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options.headers,
    },
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.message || `API Error: ${res.status}`);
  }
  return res.json();
}

// ================= 1. 状态与电台生成 =================

export const getNeteaseLoginStatus = () =>
  fetcher('/music/login-status');

export const generateRadio = (data: { user_request: string; playlist_id?: string; mode: string }) =>
  fetcher('/radio/generate', { method: 'POST', body: JSON.stringify(data) });

export const appendRadioChat = (episodeId: string, message: string, currentSong?: any) =>
  fetcher(`/radio/episodes/${episodeId}/chat`, {
    method: 'POST',
    body: JSON.stringify({ message, current_song: currentSong ?? null }),
  });

export const synthesizeHostAudio = (episodeId: string, segment_index: number) =>
  fetcher(`/radio/episodes/${episodeId}/host-audio`, { method: 'POST', body: JSON.stringify({ segment_index }) });

export const cleanupEpisodeAssets = (episodeId: string) =>
  fetcher(`/tts/episode/${episodeId}`, { method: 'DELETE' });

// ================= 2. 音乐元数据获取 =================

export const getSongDetail = (id: string) =>
  fetcher(`/music/song-detail/${id}`);

export const getSongUrl = (id: string) =>
  fetcher(`/music/song-url/${id}`);

export const getSongLyrics = async (id: string): Promise<{ lines: { time_ms: number; text: string }[] }> => {
  const raw: any = await fetcher(`/music/lyric/${id}`);
  const lines: { time_ms: number; text: string }[] = [];
  if (raw?.lyric) {
    for (const line of raw.lyric.split(/\r?\n/)) {
      const m = line.match(/\[(\d{2}):(\d{2})(?:\.(\d{1,3}))?\](.*)/);
      if (m) {
        const t = (Number(m[1]) * 60 + Number(m[2])) * 1000 + Number((m[3] || '0').padEnd(3, '0').slice(0, 3));
        const txt = m[4].trim();
        if (txt) lines.push({ time_ms: t, text: txt });
      }
    }
  }
  return { lines: lines.sort((a, b) => a.time_ms - b.time_ms) };
};

export const resolveImageUrl = (url?: string | null): string | null => {
  if (!url) return null;
  return `${API_BASE}/music/image?url=${encodeURIComponent(url)}`;
};

export const searchTracks = (query: string) =>
  fetcher(`/music/search?q=${encodeURIComponent(query)}`);

export const getPlaylistSummary = (id: string) =>
  fetcher(`/music/playlist/${id}`);

export const importPublicPlaylist = (input: string) =>
  fetcher(`/music/playlists/import?playlist_input=${encodeURIComponent(input)}`, { method: 'POST' });

// ================= 3. 曲库与偏好管理 =================

export const listTracks = () =>
  fetcher('/tracks');

export const addTrack = (trackData: any) =>
  fetcher('/tracks', { method: 'POST', body: JSON.stringify(trackData) });

export const deleteTrack = (id: string) =>
  fetcher(`/tracks/${id}`, { method: 'DELETE' });

export const blacklistTrack = (trackData: any) =>
  fetcher('/tracks/blacklist', { method: 'POST', body: JSON.stringify(trackData) });
