'use client';

import React, { useState, useEffect, useRef, useMemo } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Heart, HeartCrack, MessageSquare, X, Play, Pause,
  SkipBack, SkipForward, Volume2, ListMusic, ChevronRight,
} from 'lucide-react';
import {
  getSongUrl, getSongDetail, getSongLyrics, appendRadioChat,
  cleanupEpisodeAssets, synthesizeHostAudio, addTrack, deleteTrack,
  listTracks, blacklistTrack, resolveImageUrl,
} from '@/lib/api';

const BACKEND_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000').replace(/\/+$/, '');
function resolveBackendPath(path: string): string {
  if (path.startsWith('http://') || path.startsWith('https://')) return path;
  return `${BACKEND_BASE}${path.startsWith('/') ? '' : '/'}${path}`;
}

type LyricsLine = { time_ms: number; text: string };
type PlaybackStatus = 'idle' | 'loading' | 'playing' | 'paused' | 'error';
type VisualMode = 'cover' | 'lyrics';
type Segment = { type: string; [key: string]: any };

function formatTime(ms: number) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${(s % 60).toString().padStart(2, '0')}`;
}

function getCurrentLyricIndex(lines: LyricsLine[], t: number) {
  for (let i = lines.length - 1; i >= 0; i--) if (t >= lines[i].time_ms) return i;
  return -1;
}

export default function RadioPlayer({ episode, onClose }: { episode: any; onClose: () => void }) {
  const [segments, setSegments] = useState<Segment[]>(episode.segments || []);
  const [currentIndex, setCurrentIndex] = useState(-1);  // -1 = not ready
  const [status, setStatus] = useState<PlaybackStatus>('idle');
  const [progressMs, setProgressMs] = useState(0);
  const [durationMs, setDurationMs] = useState(0);
  const [volume, setVolume] = useState(0.86);
  const [volumeOpen, setVolumeOpen] = useState(false);
  const [visualMode, setVisualMode] = useState<VisualMode>('cover');
  const [lyrics, setLyrics] = useState<LyricsLine[]>([]);
  const [isLiked, setIsLiked] = useState(false);
  const [likedSourceIds, setLikedSourceIds] = useState<Set<string>>(new Set());
  const [likedTrackIds, setLikedTrackIds] = useState<Map<string, number>>(new Map());
  const [dislikedSourceIds, setDislikedSourceIds] = useState<Set<string>>(new Set());
  const [preferenceLoading, setPreferenceLoading] = useState<string | null>(null);
  const [queueOpen, setQueueOpen] = useState(false);
  const [chatMode, setChatMode] = useState(false);
  const [chatMessage, setChatMessage] = useState('');
  const [chatLoading, setChatLoading] = useState(false);
  const [hostText, setHostText] = useState('');
  const [streamText, setStreamText] = useState<string | null>(null);
  const [recHostText, setRecHostText] = useState('');
  const [recHostVisible, setRecHostVisible] = useState(false);
  const [discRotationDeg, setDiscRotationDeg] = useState(0);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const timeoutRef = useRef<number | null>(null);
  const lyricsContainerRef = useRef<HTMLDivElement | null>(null);
  const segmentsRef = useRef<Segment[]>(segments);
  const songUrlCache = useRef<Map<string, string>>(new Map());
  const lyricsCache = useRef<Map<string, LyricsLine[]>>(new Map());
  const discAnimRef = useRef<number | null>(null);
  const discRotationRef = useRef(0);
  const lastDiscFrameRef = useRef<number | null>(null);
  const fadeIntervalRef = useRef<number | null>(null);
  const streamIntervalRef = useRef<number | null>(null);

  const currentSegment = segments[currentIndex];
  const isSong = currentSegment?.type === 'song';
  const songs = useMemo(() => segments.filter(s => s.type === 'song'), [segments]);
  const currentLyricIndex = useMemo(() => getCurrentLyricIndex(lyrics, progressMs), [lyrics, progressMs]);

  useEffect(() => { segmentsRef.current = segments; }, [segments]);

  // 初始化：确保第一首歌 URL 就绪 → 才开始播放
  useEffect(() => {
    const segs = episode.segments || [];
    setSegments(segs);
    segmentsRef.current = segs;
    setCurrentIndex(-1);
    setStatus('idle');
    setProgressMs(0);
    setLyrics([]);
    setVisualMode('cover');
    setHostText('');
    setRecHostText('');
    setRecHostVisible(false);
    setQueueOpen(false);
    syncLibraryState();

    // 等待第一首歌资源就绪再开播
    const firstSong = segs.find((s: Segment) => s.type === 'song');
    if (firstSong) {
      Promise.all([
        getCachedSongUrl(firstSong.source_id),
        getSongDetail(firstSong.source_id).catch(() => null),
      ]).then(([url, detail]) => {
        if (detail) {
          setSegments(prev => prev.map(s =>
            s.source_id === firstSong.source_id ? { ...s, cover_url: detail.cover_url || s.cover_url, title: detail.title || s.title, artist: detail.artist || s.artist } : s
          ));
        }
        // 后续歌曲资源后台预取
        segs.forEach((s: Segment) => {
          if (s.type === 'song' && s.source_id !== firstSong.source_id) {
            getCachedSongUrl(s.source_id).catch(() => {});
            getCachedLyrics(s.source_id).catch(() => {});
          }
        });
        setCurrentIndex(0);  // 就绪，开播
      });
    }
  }, [episode.episode_id]);

  // 播放当前段
  useEffect(() => {
    if (currentIndex < 0) return;
    const seg = segmentsRef.current[currentIndex];
    if (!seg) return;
    cleanupPlayback();
    if (seg.type === 'host') {
      playHostSegment(seg, currentIndex);
    } else if (seg.type === 'song') {
      playSongSegment(seg);
    }
  }, [currentIndex]);

  // 唱片旋转
  useEffect(() => {
    if (!isSong || status !== 'playing' || visualMode !== 'cover') {
      if (discAnimRef.current) cancelAnimationFrame(discAnimRef.current);
      discAnimRef.current = null; lastDiscFrameRef.current = null; return;
    }
    const tick = (ts: number) => {
      if (lastDiscFrameRef.current !== null) {
        const dt = ts - lastDiscFrameRef.current;
        discRotationRef.current = (discRotationRef.current + dt * 0.03) % 360;
        setDiscRotationDeg(discRotationRef.current);
      }
      lastDiscFrameRef.current = ts;
      discAnimRef.current = requestAnimationFrame(tick);
    };
    discAnimRef.current = requestAnimationFrame(tick);
    return () => { if (discAnimRef.current) cancelAnimationFrame(discAnimRef.current); };
  }, [isSong, status, visualMode]);

  // 歌词滚动：切换歌词时立即跳转到当前行，后续随播放滚动
  useEffect(() => {
    if (visualMode !== 'lyrics') return;
    requestAnimationFrame(() => {
      const c = lyricsContainerRef.current;
      const active = c?.querySelector('.lyric-active');
      if (active) active.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  }, [visualMode]);
  useEffect(() => {
    const c = lyricsContainerRef.current;
    const active = c?.querySelector('.lyric-active');
    if (visualMode === 'lyrics' && active) active.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [currentLyricIndex]);

  // 音量
  useEffect(() => { if (audioRef.current) audioRef.current.volume = volume; }, [volume]);

  // 页面离开清理
  useEffect(() => {
    const epId = episode.episode_id;
    const handle = () => { fetch(`/api/tts/episode/${epId}`, { method: 'DELETE', keepalive: true }).catch(() => {}); };
    window.addEventListener('beforeunload', handle);
    return () => { window.removeEventListener('beforeunload', handle); };
  }, [episode.episode_id]);

  function cleanupPlayback() {
    if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.onended = null; audioRef.current.onerror = null;
      audioRef.current.ontimeupdate = null; audioRef.current.onloadedmetadata = null;
      audioRef.current.removeAttribute('src'); audioRef.current.load(); audioRef.current = null;
    }
    if ('speechSynthesis' in window) window.speechSynthesis.cancel();
  }

  function scheduleNext(delay = 0) {
    timeoutRef.current = window.setTimeout(() => {
      setCurrentIndex(prev => {
        if (prev + 1 >= segmentsRef.current.length) { setStatus('idle'); return prev; }
        return prev + 1;
      });
    }, delay);
  }

  // 预取后续 TTS（在放歌时并行）
  function prefetchUpcomingTTS(fromIdx: number) {
    for (let i = fromIdx + 1; i < segmentsRef.current.length; i++) {
      const seg = segmentsRef.current[i];
      if (seg.type === 'host' && !seg._chatOnly) {
        synthesizeHostAudio(episode.episode_id, i).catch(() => {});
      }
    }
  }

  // ── Host ──
  async function playHostSegment(seg: Segment, idx: number) {
    setStatus('loading'); setLyrics([]); setVisualMode('cover');
    const text = seg.text || '';
    const isChatOnly = seg._chatOnly === true;

    if (isChatOnly) {
      setHostText(''); let ci = 0;
      const ti = setInterval(() => { ci++; if (ci <= text.length) setHostText(text.slice(0, ci)); else clearInterval(ti); }, 50);
      setTimeout(() => { clearInterval(ti); scheduleNext(1800); }, text.length * 50 + 1200);
      setStatus('playing'); return;
    }

    setHostText(text);
    try {
      const result = await synthesizeHostAudio(episode.episode_id, idx);
      if (result?.audio_url) {
        const audio = new Audio(resolveBackendPath(result.audio_url)); audio.volume = volume; audioRef.current = audio;
        audio.onended = () => { prefetchUpcomingTTS(idx); scheduleNext(600); };
        audio.onerror = () => fallbackSpeech(text);
        await audio.play(); setStatus('playing'); return;
      }
    } catch {}
    setHostText(''); let ci = 0;
    const ti = setInterval(() => { ci++; if (ci <= text.length) setHostText(text.slice(0, ci)); else clearInterval(ti); }, 60);
    fallbackSpeech(text);
  }

  function fallbackSpeech(text: string) {
    if ('speechSynthesis' in window) {
      const u = new SpeechSynthesisUtterance(text); u.lang = 'zh-CN'; u.rate = 0.88; u.volume = volume;
      u.onend = () => scheduleNext(600); u.onerror = () => scheduleNext(1000);
      window.speechSynthesis.speak(u); setStatus('playing');
    } else {
      setTimeout(() => scheduleNext(1200), text.length * 60 + 800); setStatus('playing');
    }
  }

  // ── Song ──
  async function playSongSegment(seg: Segment) {
    setStatus('loading'); setLyrics([]); setHostText('');
    const srcId = seg.source_id;

    getCachedLyrics(srcId).then(lines => { setLyrics(lines); }).catch(() => {});
    // 后台预取后续 TTS
    prefetchUpcomingTTS(segmentsRef.current.indexOf(seg));

    try {
      const [detail, urlData] = await Promise.all([
        getSongDetail(srcId).catch(() => null),
        getCachedSongUrl(srcId),
      ]);
      if (detail?.cover_url) setSegments(prev => prev.map(s => s.source_id === srcId ? {
        ...s, cover_url: detail.cover_url, title: detail.title || s.title, artist: detail.artist || s.artist,
      } : s));
      if (!urlData) { console.warn('No URL for:', srcId); throw new Error('No URL'); }
      const audio = new Audio(urlData); audio.preload = 'auto'; audio.volume = volume; audioRef.current = audio;
      audio.onloadedmetadata = () => { if (Number.isFinite(audio.duration)) setDurationMs(audio.duration * 1000); };
      audio.ontimeupdate = () => { setProgressMs(audio.currentTime * 1000); if (Number.isFinite(audio.duration)) setDurationMs(audio.duration * 1000); };
      audio.onended = () => scheduleNext(400);
      audio.onerror = (e) => { console.warn('Song error:', srcId, e); setStatus('error'); scheduleNext(900); };
      await audio.play(); setStatus('playing');
    } catch (e) { console.warn('playSong failed:', e); setStatus('error'); scheduleNext(900); }
  }

  async function getCachedSongUrl(srcId: string): Promise<string | null> {
    if (songUrlCache.current.has(srcId)) return songUrlCache.current.get(srcId)!;
    try { const r = await getSongUrl(srcId); if (r?.playable && r?.url) { songUrlCache.current.set(srcId, r.url); return r.url; } } catch {}
    return null;
  }

  async function getCachedLyrics(srcId: string): Promise<LyricsLine[]> {
    if (lyricsCache.current.has(srcId)) return lyricsCache.current.get(srcId)!;
    try { const r = await getSongLyrics(srcId); lyricsCache.current.set(srcId, r.lines || []); return r.lines || []; } catch { return []; }
  }

  async function syncLibraryState() {
    try { const tracks = await listTracks(); const ids = new Set<string>(); const idMap = new Map<string, number>();
      tracks.forEach((t: any) => { ids.add(t.source_id); idMap.set(t.source_id, t.id); }); setLikedSourceIds(ids); setLikedTrackIds(idMap);
    } catch {}
  }

  // ── 控制栏 ──
  function togglePlay() {
    if (status === 'playing') { audioRef.current?.pause(); setStatus('paused'); if ('speechSynthesis' in window) window.speechSynthesis.pause(); return; }
    if (status === 'paused') {
      if (audioRef.current?.src) { audioRef.current.play().then(() => setStatus('playing')).catch(() => {}); }
      else if ('speechSynthesis' in window && window.speechSynthesis.paused) { window.speechSynthesis.resume(); setStatus('playing'); }
    }
  }

  function handlePrev() {
    const prev = [...segmentsRef.current].map((s, i) => ({ s, i })).reverse().find(x => x.i < currentIndex && x.s.type === 'song');
    if (prev) switchTo(prev.i);
  }

  function handleNext() {
    const n = segmentsRef.current.findIndex((s, i) => i > currentIndex && s.type === 'song');
    if (n >= 0) switchTo(n);
  }

  function switchTo(idx: number) { if (idx < 0 || idx >= segmentsRef.current.length) return; cleanupPlayback(); setCurrentIndex(idx); }

  function handleSeek(val: number) { setProgressMs(val); if (audioRef.current) audioRef.current.currentTime = val / 1000; }

  const currentSong = isSong ? currentSegment : null;
  const nextDisplaySong = useMemo(() => currentSong || segments.slice(currentIndex + 1).find(s => s.type === 'song') || null, [currentIndex, currentSong, segments]);
  const coverSrc = resolveImageUrl(nextDisplaySong?.cover_url);

  // ── 喜欢/不喜欢 ──
  async function handleLike() {
    if (!currentSong || preferenceLoading) return; setPreferenceLoading('like');
    try {
      if (likedSourceIds.has(currentSong.source_id)) {
        const tid = likedTrackIds.get(currentSong.source_id) ?? currentSong.track_id;
        if (tid) await deleteTrack(tid);
        setLikedSourceIds(prev => { const n = new Set(prev); n.delete(currentSong.source_id); return n; });
      } else {
        const saved = await addTrack({ source: 'netease', source_id: currentSong.source_id, title: currentSong.title, artist: currentSong.artist, album: currentSong.album, cover_url: currentSong.cover_url, duration_ms: currentSong.duration_ms });
        setLikedSourceIds(prev => new Set(prev).add(currentSong.source_id));
        setLikedTrackIds(prev => new Map(prev).set(currentSong.source_id, saved.id));
      }
    } catch {} setPreferenceLoading(null);
  }

  async function handleDislike() {
    if (!currentSong || preferenceLoading) return; setPreferenceLoading('dislike');
    try {
      await blacklistTrack({ source: 'netease', source_id: currentSong.source_id, title: currentSong.title, artist: currentSong.artist, reason: 'player_dislike' });
      setLikedSourceIds(prev => { const n = new Set(prev); n.delete(currentSong.source_id); return n; });
      setDislikedSourceIds(prev => new Set(prev).add(currentSong.source_id));
      setIsLiked(false);
    } catch {} setPreferenceLoading(null);
  }

  // ── 聊天 ──
  async function handleChatSubmit() {
    if (!chatMessage.trim() || chatLoading) return;
    setChatLoading(true); const msg = chatMessage; setChatMessage(''); setChatMode(false);

    try {
      const result = await appendRadioChat(episode.episode_id, msg, currentSong);
      if (!result?.segments?.length) { setChatLoading(false); return; }

      const hasSong = result.segments.some((s: any) => s.type === 'song');

      if (!hasSong) {
        // 纯聊天 → 流式显示，不插入队列，不影响播放
        const hostSeg = result.segments[0];
        if (hostSeg?.text) streamTextAnimated(hostSeg.text);
      } else {
        // 推荐歌曲 → 串词覆盖层（与电台串词样式相同）+ 原歌渐弱
        const hostSeg = result.segments.find((s: any) => s.type === 'host');
        const songSeg = result.segments.find((s: any) => s.type === 'song');

        if (hostSeg?.text) {
          setRecHostText(hostSeg.text);
          setRecHostVisible(true);

          // 当前歌曲渐弱
          const fadeAudio = audioRef.current;
          if (fadeAudio) {
            let v = volume;
            const fadeInterval = setInterval(() => {
              v -= 0.06;
              if (v <= 0) { clearInterval(fadeInterval); fadeAudio.volume = 0; }
              else fadeAudio.volume = v;
            }, 80);
          }

          // 预取推荐歌曲资源
          if (songSeg) {
            getCachedSongUrl(songSeg.source_id).catch(() => {});
            getCachedLyrics(songSeg.source_id).catch(() => {});
            getSongDetail(songSeg.source_id).then(d => {
              if (d?.cover_url) setSegments(prev => prev.map(seg =>
                seg.source_id === songSeg.source_id ? { ...seg, cover_url: d.cover_url, title: d.title || seg.title, artist: d.artist || seg.artist } : seg
              ));
            }).catch(() => {});
          }

          // 生成串词 TTS，等 TTS 就绪后再播放（不要浏览器语音）
          try {
            const tts = await synthesizeHostAudio(episode.episode_id, -1);
            if (tts?.audio_url) {
              const audio = new Audio(resolveBackendPath(tts.audio_url)); audio.volume = volume;
              audio.onended = () => finishRecommendation(songSeg);
              audio.onerror = () => {
                // TTS 失败：纯文字显示 2 秒后切歌，不用机器音
                setTimeout(() => finishRecommendation(songSeg), 2000);
              };
              await audio.play();
            } else {
              // 无 TTS 文件：纯文字显示 2 秒后切歌
              setTimeout(() => finishRecommendation(songSeg), 2000);
            }
          } catch {
            // 出错也等 2 秒再切
            setTimeout(() => finishRecommendation(songSeg), 2000);
          }
        }
      }
    } catch {} setChatLoading(false);
  }

  function finishRecommendation(songSeg: any) {
    setRecHostVisible(false);
    setRecHostText('');
    // 切到推荐歌曲
    if (songSeg) {
      const newSegs = [...segmentsRef.current];
      const insertIdx = currentIndex + 1;
      newSegs.splice(insertIdx, 0, songSeg);
      setSegments(newSegs);
      segmentsRef.current = newSegs;
      cleanupPlayback();
      // 恢复音量
      if (audioRef.current) audioRef.current.volume = volume;
      setCurrentIndex(insertIdx);
    }
  }

  // 流式显示文字（逐字出现 → 停留 → 自动消散）
  function streamTextAnimated(text: string) {
    if (streamIntervalRef.current) clearInterval(streamIntervalRef.current);
    setStreamText(''); let ci = 0; let draft = '';
    streamIntervalRef.current = window.setInterval(() => {
      ci++; draft = text.slice(0, ci); setStreamText(draft);
      if (ci >= text.length) {
        clearInterval(streamIntervalRef.current!); streamIntervalRef.current = null;
        // 停留 4 秒后消散
        setTimeout(() => setStreamText(null), 4000);
      }
    }, 40);
  }

  // ── 退出 ──
  function handleClose() {
    if (fadeIntervalRef.current) return; let vol = volume;
    fadeIntervalRef.current = window.setInterval(() => {
      vol -= 0.08;
      if (vol <= 0) {
        if (fadeIntervalRef.current) clearInterval(fadeIntervalRef.current); fadeIntervalRef.current = null;
        cleanupPlayback(); cleanupEpisodeAssets(episode.episode_id).catch(() => {}); onClose();
      } else { if (audioRef.current) audioRef.current.volume = vol; }
    }, 160);
  }

  return (
    <div className="relative w-full h-full flex flex-col items-center justify-center overflow-hidden">
      {/* 背景 */}
      <img
        src={coverSrc || ''} alt=""
        className="absolute inset-0 w-full h-full object-cover opacity-20 blur-[100px] transition-all duration-1000"
        onError={(e) => { (e.target as HTMLElement).style.display = 'none'; }}
      />

      {/* 关闭 */}
      <button onClick={handleClose} className="absolute top-6 left-6 text-neutral-500 hover:text-white z-40 transition-all duration-300">
        <X className="w-8 h-8" strokeWidth={1} />
      </button>

      {/* 聊天流式回复 — 自动消散，不影响歌曲播放 */}
      <AnimatePresence>
        {streamText && (
          <motion.div
            initial={{ opacity: 0, y: -8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -16 }}
            transition={{ duration: 0.4 }}
            className="absolute top-24 left-1/2 -translate-x-1/2 z-50 w-full max-w-md px-6 pointer-events-none"
          >
            <div className="bg-neutral-900/70 backdrop-blur-lg border border-neutral-800/60 rounded-2xl px-5 py-3 shadow-xl">
              <p className="text-sm text-neutral-300 leading-relaxed text-center">{streamText}</p>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <div className="relative z-10 flex flex-col items-center w-full max-w-2xl px-4">
        {currentIndex < 0 ? (
          <div className="flex flex-col items-center justify-center min-h-[60vh]">
            <div className="w-4 h-4 bg-white/50 rounded-full animate-pulse shadow-[0_0_20px_rgba(255,255,255,0.3)]" />
            <p className="text-neutral-500 text-sm mt-6 tracking-wider">正在调频...</p>
          </div>
        ) : (
        <AnimatePresence mode="wait">
          {currentSegment?.type === 'host' ? (
            <motion.div key="host" initial={{ opacity: 0, scale: 0.8 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, filter: 'blur(10px)' }} className="flex flex-col items-center">
              <motion.div
                animate={{ boxShadow: ['0px 0px 40px rgba(255,255,255,0.1)', '0px 0px 80px rgba(255,255,255,0.3)', '0px 0px 40px rgba(255,255,255,0.1)'] }}
                transition={{ duration: 4, repeat: Infinity }}
                className="w-32 h-32 rounded-full bg-neutral-800/50 backdrop-blur-md border border-neutral-700/50 mb-12 flex items-center justify-center"
              >
                <div className="w-2 h-2 bg-white rounded-full" />
              </motion.div>
              <p className="text-xl md:text-2xl font-light text-neutral-200 text-center leading-relaxed max-w-lg">{hostText}<span className="animate-pulse">|</span></p>
            </motion.div>
          ) : (
            <motion.div key="song" initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: 0.9 }} className="flex flex-col items-center w-full">
              {/* 同一位置：唱片封面 ↔ 歌词切换 */}
              <div className="relative w-72 h-72 md:w-80 md:h-80">
                <AnimatePresence mode="wait">
                  {visualMode === 'cover' ? (
                    <motion.div
                      key="cover"
                      initial={{ opacity: 0, scale: 0.9 }}
                      animate={{ opacity: 1, scale: 1 }}
                      exit={{ opacity: 0, scale: 0.9 }}
                      transition={{ duration: 0.3 }}
                      className="absolute inset-0 cursor-pointer"
                      onClick={() => setVisualMode('lyrics')}
                    >
                      <motion.div
                        animate={{ rotate: isSong && status === 'playing' ? 360 : 0 }}
                        transition={{ duration: 20, repeat: isSong && status === 'playing' ? Infinity : 0, ease: 'linear' }}
                        className="w-full h-full rounded-full border-[8px] border-neutral-900 shadow-2xl overflow-hidden"
                      >
                        <img src={coverSrc || 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=400'} alt=""
                          className="w-full h-full object-cover scale-110"
                          onError={(e) => { (e.target as HTMLImageElement).src = 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=400'; }} />
                        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                          <div className="w-1/3 h-1/3 rounded-full border-[10px] border-neutral-900 bg-neutral-800 flex items-center justify-center shadow-inner">
                            <div className="w-4 h-4 bg-neutral-900 rounded-full" />
                          </div>
                        </div>
                      </motion.div>
                    </motion.div>
                  ) : (
                    <motion.div
                      key="lyrics"
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      exit={{ opacity: 0 }}
                      transition={{ duration: 0.3 }}
                                            className="absolute inset-0 w-full h-full bg-[#0a0a0a]/0 shadow-2xl overflow-hidden cursor-pointer flex items-center justify-center"
                      onClick={() => setVisualMode('cover')}
                    >
                      <div
                        ref={lyricsContainerRef}
                        className="w-full h-full overflow-y-auto px-6 py-16 text-center scrollbar-hide"
                        style={{
                          maskImage: 'linear-gradient(to bottom, transparent 0%, black 15%, black 85%, transparent 100%)',
                          WebkitMaskImage: 'linear-gradient(to bottom, transparent 0%, black 15%, black 85%, transparent 100%)',
                        }}
                      >
                        {lyrics.length === 0
                          ? <p className="text-neutral-500 text-sm mt-20">暂无歌词</p>
                          : lyrics.map((line, i) => (
                            <p key={i} className={`transition-all duration-300 py-1 ${i === currentLyricIndex ? 'text-white text-lg scale-110 lyric-active' : 'text-neutral-500 text-sm scale-100'}`}>{line.text}</p>
                          ))}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>

              {/* 歌曲信息 */}
              <div className="mt-10 w-full flex items-center justify-between px-4">
                <button onClick={handleDislike} disabled={!currentSong || preferenceLoading !== null} className="p-3 transition-colors disabled:opacity-30">
                  <HeartCrack strokeWidth={1.5} className={`w-5 h-5 transition-colors ${dislikedSourceIds.has(currentSong?.source_id) ? 'text-red-400 fill-red-400' : 'text-neutral-600 hover:text-red-400'}`} />
                </button>
                <div className="text-center flex-1 px-4">
                  <h2 className="text-xl md:text-2xl font-medium text-white mb-1">{nextDisplaySong?.title || '...'}</h2>
                  <p className="text-sm text-neutral-400">{nextDisplaySong?.artist || '...'}</p>
                </div>
                <button onClick={handleLike} disabled={!currentSong || preferenceLoading !== null} className="p-3 transition-colors disabled:opacity-30">
                  <Heart className={`w-5 h-5 transition-colors ${likedSourceIds.has(currentSong?.source_id) ? 'text-red-400 fill-red-400' : 'text-neutral-600 hover:text-red-400'}`} strokeWidth={1.5} />
                </button>
              </div>

              {/* 进度条 */}
              {isSong ? (
                <div className="w-full flex items-center gap-3 mt-6 px-4">
                  <span className="text-xs text-neutral-500 w-10 text-right">{formatTime(progressMs)}</span>
                  <input type="range" min={0} max={Math.max(durationMs, progressMs, 1)} value={Math.min(progressMs, Math.max(durationMs, progressMs, 1))}
                    onChange={e => handleSeek(Number(e.target.value))} className="flex-1 accent-amber-500 h-1 cursor-pointer" />
                  <span className="text-xs text-neutral-500 w-10">{formatTime(durationMs)}</span>
                </div>
              ) : <div className="h-8 mt-6" />}

              {/* 控制栏 */}
              <div className="flex items-center justify-center gap-4 mt-4">
                <div className="relative">
                  <button onClick={() => setVolumeOpen(v => !v)} className="p-2 text-neutral-400 hover:text-white transition-colors"><Volume2 className="w-5 h-5" /></button>
                  {volumeOpen && (
                    <div className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 p-3 bg-neutral-900 border border-neutral-800 rounded-xl shadow-2xl flex items-center justify-center">
                      <input type="range" min={0} max={1} step={0.01} value={volume}
                        onChange={e => setVolume(Number(e.target.value))}
                        className="h-24 accent-amber-500 cursor-pointer"
                        style={{ writingMode: 'vertical-lr', direction: 'rtl' }} />
                    </div>
                  )}
                </div>
                <button onClick={handlePrev} className="p-2 text-neutral-400 hover:text-white transition-colors"><SkipBack className="w-5 h-5" /></button>
                <button onClick={togglePlay} className="p-4 bg-amber-600/80 hover:bg-amber-500 rounded-full text-white transition-colors shadow-lg">
                  {status === 'playing' ? <Pause className="w-6 h-6" /> : <Play className="w-6 h-6" />}
                </button>
                <button onClick={handleNext} className="p-2 text-neutral-400 hover:text-white transition-colors"><SkipForward className="w-5 h-5" /></button>
                <div className="relative">
                  <button onClick={() => setQueueOpen(v => !v)} className="p-2 text-neutral-400 hover:text-white transition-colors"><ListMusic className="w-5 h-5" /></button>
                  {queueOpen && (
                    <div className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 w-72 max-h-60 overflow-y-auto bg-neutral-900 border border-neutral-800 rounded-xl p-2 shadow-2xl z-30">
                      {songs.map((s, i) => (
                        <button key={i} onClick={() => { setQueueOpen(false); switchTo(segmentsRef.current.indexOf(s)); }}
                          className={`w-full flex items-center gap-3 px-3 py-2 rounded-lg text-left text-sm transition-colors ${currentSegment === s ? 'bg-neutral-700 text-white' : 'text-neutral-400 hover:bg-neutral-800'}`}>
                          <span className="text-xs w-5 text-right">{String(i + 1).padStart(2, '0')}</span>
                          <span className="flex-1 truncate">{s.title}</span><ChevronRight className="w-3 h-3 text-neutral-600 flex-shrink-0" />
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              {/* 聊天按钮 */}
              <div className="relative mt-6">
                <button onClick={() => setChatMode(true)} className="text-xs text-neutral-500 hover:text-neutral-300 transition-colors flex items-center gap-1">
                  <MessageSquare className="w-3 h-3" /> 悄悄话
                </button>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
        )}
      </div>

      <audio ref={audioRef} className="hidden" />

      {/* 推荐歌曲时的主持人覆盖层（与电台串词样式一致） */}
      <AnimatePresence>
        {recHostVisible && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.4 }}
            className="absolute inset-0 z-30 flex flex-col items-center justify-center bg-neutral-950/60 backdrop-blur-sm"
          >
            <motion.div
              animate={{ boxShadow: ['0px 0px 40px rgba(255,255,255,0.1)', '0px 0px 80px rgba(255,255,255,0.3)', '0px 0px 40px rgba(255,255,255,0.1)'] }}
              transition={{ duration: 4, repeat: Infinity }}
              className="w-24 h-24 rounded-full bg-neutral-800/50 backdrop-blur-md border border-neutral-700/50 mb-8 flex items-center justify-center"
            >
              <div className="w-2 h-2 bg-white rounded-full" />
            </motion.div>
            <p className="text-xl font-light text-neutral-200 text-center leading-relaxed max-w-lg px-6">
              {recHostText}<span className="animate-pulse">|</span>
            </p>
          </motion.div>
        )}
      </AnimatePresence>

      {/* 聊天输入框 */}
      <AnimatePresence>
        {chatMode && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-end justify-center pb-12"
          >
            <motion.div
              initial={{ y: 100 }} animate={{ y: 0 }} exit={{ y: 100 }}
              className="relative w-full max-w-md px-6"
            >
              <input autoFocus type="text" value={chatMessage} onChange={e => setChatMessage(e.target.value)}
                placeholder="来点更动感的..." disabled={chatLoading}
                className="w-full bg-neutral-800/90 backdrop-blur-xl border border-neutral-700 text-white px-6 py-4 rounded-full shadow-2xl focus:outline-none focus:border-neutral-500 disabled:opacity-50"
                onKeyDown={e => { if (e.key === 'Enter') handleChatSubmit(); if (e.key === 'Escape') setChatMode(false); }} />
            </motion.div>
            <div className="fixed inset-0 -z-10" onClick={() => setChatMode(false)} />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
