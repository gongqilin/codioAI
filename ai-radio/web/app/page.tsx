'use client';

import React, { useState, useEffect, useRef } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { RadioTower, Sparkles, Library } from 'lucide-react';
import RadioPlayer from '@/components/RadioPlayer';
import TrackSearch from '@/components/TrackSearch';
import { generateRadio, getNeteaseLoginStatus } from '@/lib/api';

export default function Home() {
  const [loginStatus, setLoginStatus] = useState({ has_cookie: false });
  const [viewMode, setViewMode] = useState<'radio' | 'library'>('radio');
  const [isGenerating, setIsGenerating] = useState(false);
  const [genPhase, setGenPhase] = useState(0);
  const [sessions, setSessions] = useState<any[]>([]);
  const [userRequest, setUserRequest] = useState('');
  const [error, setError] = useState<string | null>(null);
  const phaseIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const loadingPhrases = [
    "正在感受你的心情...",
    "在曲库中捕捞几颗遗珠...",
    "DJ 正在为你写稿...",
    "调频中，即将播放..."
  ];

  useEffect(() => {
    getNeteaseLoginStatus().then(status => setLoginStatus(status));
  }, []);

  const handleGenerate = async () => {
    if (!userRequest.trim()) return;

    setIsGenerating(true);
    setGenPhase(0);
    setError(null);

    // 阶段切换：前 3 段每段 4 秒，第 4 段持续到请求回来
    let phase = 0;
    const interval = setInterval(() => {
      phase = Math.min(phase + 1, 3);
      setGenPhase(phase);
      // 到达第 4 段后不再切换
      if (phase === 3) clearInterval(interval);
    }, 4000);
    phaseIntervalRef.current = interval;

    try {
      const episode = await generateRadio({ mode: "agent", user_request: userRequest });
      if (phaseIntervalRef.current) clearInterval(phaseIntervalRef.current);
      phaseIntervalRef.current = null;
      if (episode && episode.episode_id != null) {
        setSessions([{ id: episode.episode_id, prompt: userRequest, episode }]);
      } else {
        setError("返回数据异常，请重试");
      }
    } catch (err: any) {
      if (phaseIntervalRef.current) clearInterval(phaseIntervalRef.current);
      phaseIntervalRef.current = null;
      setError(err?.message || "生成失败，请检查后端是否运行");
      console.error(err);
    } finally {
      setIsGenerating(false);
    }
  };

  return (
    <div className="relative min-h-screen bg-neutral-950 text-neutral-100 overflow-hidden font-sans">
      {/* 状态灯塔 (顶部居中) */}
      <div className="absolute top-6 left-1/2 -translate-x-1/2 z-50">
        <motion.div
          className="flex items-center gap-3 cursor-pointer group"
          whileHover={{ scale: 1.15 }}
          transition={{ duration: 0.25 }}
        >
        <motion.div
          animate={{
            boxShadow: loginStatus.has_cookie
              ? ["0px 0px 4px #4ade80", "0px 0px 16px #4ade80", "0px 0px 4px #4ade80"]
              : ["0px 0px 2px #ef4444", "0px 0px 8px #ef4444", "0px 0px 2px #ef4444"],
            opacity: loginStatus.has_cookie ? [0.6, 1, 0.6] : [0.3, 0.8, 0.3]
          }}
          transition={{ duration: 3, repeat: Infinity, ease: "easeInOut" }}
          className={`w-2 h-2 rounded-full transition-all duration-300 group-hover:scale-150 group-hover:opacity-100 ${loginStatus.has_cookie ? 'bg-green-400' : 'bg-red-500'}`}
        />
        <span className="text-xs text-neutral-500 transition-all duration-300 group-hover:text-neutral-300 tracking-widest">
          {loginStatus.has_cookie ? "灵魂链接正常" : "灵魂链接已断开"}
        </span>
      </motion.div>
      </div>

      {/* 主视图区 */}
      <AnimatePresence mode="wait">
        {sessions.length > 0 && !isGenerating ? (
          <motion.div
            key="player"
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, filter: "blur(10px)" }}
            transition={{ duration: 0.8 }}
            className="absolute inset-0"
          >
            <RadioPlayer
              episode={sessions[0].episode}
              onClose={() => setSessions([])}
            />
          </motion.div>
        ) : (
          <motion.div
            key="generator"
            className="flex flex-col items-center justify-center min-h-screen z-10 relative"
            exit={{ opacity: 0 }}
          >
            <motion.div
              animate={{ rotate: 360 }}
              transition={{ duration: 100, repeat: Infinity, ease: "linear" }}
              className="absolute w-[800px] h-[800px] bg-gradient-to-tr from-indigo-900/20 to-purple-900/20 rounded-full blur-3xl -z-10"
            />

            {!isGenerating ? (
              <motion.div className="flex flex-col items-center gap-6 w-full max-w-md px-6">
                <RadioTower className="w-16 h-16 text-neutral-600 mb-4" strokeWidth={1} />
                <div className="relative w-full">
                  <input
                    type="text"
                    value={userRequest}
                    onChange={(e) => setUserRequest(e.target.value)}
                    placeholder="来点下雨天听的歌..."
                    className="w-full bg-neutral-900/50 border border-neutral-800 text-center text-lg py-4 rounded-full focus:outline-none focus:border-neutral-600 focus:bg-neutral-900 transition-all text-neutral-200 placeholder:text-neutral-700 shadow-inner"
                    onKeyDown={(e) => e.key === 'Enter' && handleGenerate()}
                  />
                  <button
                    onClick={handleGenerate}
                    className="absolute right-2 top-1/2 -translate-y-1/2 p-2 bg-neutral-800 rounded-full hover:bg-neutral-700 transition-colors"
                  >
                    <Sparkles className="w-5 h-5 text-neutral-300" />
                  </button>
                </div>

                {/* 错误提示 */}
                {error && (
                  <motion.p
                    initial={{ opacity: 0, y: 5 }}
                    animate={{ opacity: 1, y: 0 }}
                    className="text-red-400/80 text-sm text-center"
                  >
                    {error}
                  </motion.p>
                )}

                <button
                  onClick={() => setViewMode('library')}
                  className="flex items-center gap-2 text-sm text-neutral-500 hover:text-neutral-300 transition-colors mt-8"
                >
                  <Library className="w-4 h-4" /> 打开音乐收藏罐
                </button>
              </motion.div>
            ) : (
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                className="flex flex-col items-center"
              >
                <motion.div
                  animate={{ scale: [1, 1.1, 1], opacity: [0.5, 1, 0.5] }}
                  transition={{ duration: 2, repeat: Infinity }}
                  className="w-4 h-4 bg-white rounded-full shadow-[0_0_20px_rgba(255,255,255,0.8)] mb-8"
                />
                <AnimatePresence mode="wait">
                  <motion.p
                    key={genPhase}
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -10 }}
                    className="text-neutral-400 tracking-wider text-sm"
                  >
                    {loadingPhrases[genPhase]}
                  </motion.p>
                </AnimatePresence>
              </motion.div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* 曲库视图 */}
      {viewMode === 'library' && (
        <TrackSearch
          onBack={() => setViewMode('radio')}
        />
      )}
    </div>
  );
}
