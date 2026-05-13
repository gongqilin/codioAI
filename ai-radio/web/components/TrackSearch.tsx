'use client';

import React, { useState, useEffect } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Search, ArrowLeft, Disc3, Loader2, Sparkles, X } from 'lucide-react';
import { listTracks, searchTracks, importPublicPlaylist, addTrack, deleteTrack } from '@/lib/api';

export default function TrackSearch({ onBack }: { onBack: () => void }) {
  const [libraryTracks, setLibraryTracks] = useState<any[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<any[]>([]);
  const [isSearching, setIsSearching] = useState(false);

  // 歌单导入状态
  const [playlistLink, setPlaylistLink] = useState('');
  const [isImporting, setIsImporting] = useState(false);
  const [importMessage, setImportMessage] = useState('');

  // 初始加载收藏罐
  useEffect(() => {
    fetchLibrary();
  }, []);

  const fetchLibrary = async () => {
    try {
      const data = await listTracks();
      setLibraryTracks(data || []);
    } catch (error) {
      console.error("无法获取音乐罐:", error);
    }
  };

  // 搜索逻辑
  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setIsSearching(true);
    try {
      const results = await searchTracks(searchQuery);
      setSearchResults(results || []);
    } catch (error) {
      console.error(error);
    } finally {
      setIsSearching(false);
    }
  };

  // 导入歌单魔法
  const handleImport = async () => {
    if (!playlistLink.trim()) return;
    setIsImporting(true);
    setImportMessage('');
    try {
      // 触发漩涡动画期间发起请求
      const res = await importPublicPlaylist(playlistLink);
      setImportMessage(`为你捕捞到 ${res.imported_count} 颗珍珠，已收入瓶中。`);
      setPlaylistLink('');
      fetchLibrary(); // 刷新本地曲库
    } catch (error) {
      setImportMessage('捕捞失败，似乎这片海域被封锁了。');
    } finally {
      setIsImporting(false);
      setTimeout(() => setImportMessage(''), 4000); // 4秒后消息消散
    }
  };

  // 移出曲库：长按挣扎消散的平替方案（点击后带粒子消散动效）
  const handleRemove = async (id: string) => {
    try {
      await deleteTrack(id);
      setLibraryTracks(prev => prev.filter(t => t.id !== id));
    } catch (error) {
      console.error(error);
    }
  };

  const handleAdd = async (track: any) => {
    try {
      await addTrack(track);
      fetchLibrary(); // 更新本地
      // 从搜索结果中移除或标记已添加
      setSearchResults(prev => prev.filter(t => t.source_id !== track.source_id));
    } catch (error) {
      console.error(error);
    }
  };

  return (
    <div className="absolute inset-0 bg-neutral-950 flex flex-col p-6 overflow-hidden z-20">
      {/* 顶部导航 */}
      <div className="flex items-center justify-between mb-8">
        <button
          onClick={onBack}
          className="flex items-center gap-2 text-neutral-400 hover:text-white transition-colors group"
        >
          <ArrowLeft className="w-5 h-5 group-hover:-translate-x-1 transition-transform" />
          <span className="tracking-widest text-sm">返回星空</span>
        </button>
        <h2 className="text-xl font-light text-neutral-200 tracking-[0.2em]">音乐收藏罐</h2>
      </div>

      <div className="flex-1 flex flex-col md:flex-row gap-8 overflow-hidden">

        {/* 左侧：搜索与捕捞区 */}
        <div className="w-full md:w-1/3 flex flex-col gap-6 relative z-10">
          {/* 歌单漩涡导入器 */}
          <div className="bg-neutral-900/40 p-6 rounded-3xl border border-neutral-800/50 backdrop-blur-md relative overflow-hidden">
            <h3 className="text-neutral-400 text-sm mb-4 tracking-widest flex items-center gap-2">
              <Disc3 className="w-4 h-4" /> 投入歌单链接
            </h3>
            <div className="flex gap-2 relative z-10">
              <input
                type="text"
                value={playlistLink}
                onChange={(e) => setPlaylistLink(e.target.value)}
                placeholder="网易云歌单 URL..."
                className="flex-1 bg-neutral-950/50 border border-neutral-800 rounded-full px-4 py-2 text-sm text-neutral-200 focus:outline-none focus:border-neutral-600"
              />
              <button
                onClick={handleImport}
                disabled={isImporting || !playlistLink}
                className="w-10 h-10 flex items-center justify-center bg-neutral-800 rounded-full hover:bg-neutral-700 disabled:opacity-50 transition-colors"
              >
                {isImporting ? <Loader2 className="w-4 h-4 animate-spin text-white" /> : <Sparkles className="w-4 h-4 text-white" />}
              </button>
            </div>

            {/* 导入结果文字提示 */}
            <AnimatePresence>
              {importMessage && (
                <motion.p
                  initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}
                  className="text-xs text-green-400 mt-4 tracking-wide text-center"
                >
                  {importMessage}
                </motion.p>
              )}
            </AnimatePresence>

            {/* 漩涡特效背景 */}
            {isImporting && (
              <motion.div
                animate={{ rotate: 360, scale: [1, 2, 1] }}
                transition={{ duration: 2, repeat: Infinity, ease: "linear" }}
                className="absolute inset-0 bg-[radial-gradient(circle,rgba(74,222,128,0.1)_0%,transparent_70%)] pointer-events-none"
              />
            )}
          </div>

          {/* 单曲搜索 */}
          <form onSubmit={handleSearch} className="relative">
            <Search className="absolute left-4 top-1/2 -translate-y-1/2 w-4 h-4 text-neutral-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜索网易云单曲..."
              className="w-full bg-neutral-900/40 border border-neutral-800 rounded-full pl-12 pr-4 py-3 text-sm text-neutral-200 focus:outline-none focus:border-neutral-500 focus:bg-neutral-900 transition-all backdrop-blur-md"
            />
          </form>

          {/* 搜索结果 (像水母一样浮现) */}
          <div className="flex-1 overflow-y-auto scrollbar-hide space-y-2 pb-10">
            <AnimatePresence>
              {searchResults.map((track, i) => (
                <motion.div
                  key={track.source_id}
                  initial={{ opacity: 0, y: 30 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.9 }}
                  transition={{ delay: i * 0.05 }}
                  className="group flex items-center justify-between p-3 rounded-2xl hover:bg-neutral-800/50 transition-colors"
                >
                  <div className="flex flex-col truncate pr-4">
                    <span className="text-sm text-neutral-200 truncate">{track.title}</span>
                    <span className="text-xs text-neutral-500 truncate">{track.artist}</span>
                  </div>
                  <button
                    onClick={() => handleAdd(track)}
                    className="opacity-0 group-hover:opacity-100 p-2 text-neutral-400 hover:text-white transition-all bg-neutral-800 rounded-full"
                  >
                    <Disc3 className="w-4 h-4" />
                  </button>
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
        </div>

        {/* 右侧：玻璃罐本体 (已收藏曲库) */}
        <div className="flex-1 relative bg-gradient-to-b from-neutral-900/20 to-neutral-950 border border-neutral-800/30 rounded-[3rem] overflow-hidden p-8 backdrop-blur-xl shadow-inner">
          <div className="absolute top-0 left-1/2 -translate-x-1/2 w-32 h-1 bg-white/10 rounded-b-full blur-[2px]" /> {/* 玻璃罐反光高光 */}

          <div className="h-full overflow-y-auto scrollbar-hide flex flex-wrap content-start gap-4">
            <AnimatePresence>
              {libraryTracks.map((track) => (
                <motion.div
                  layout
                  key={track.id}
                  initial={{ opacity: 0, scale: 0.5 }}
                  animate={{ opacity: 1, scale: 1 }}
                  exit={{ opacity: 0, scale: 0, filter: "blur(10px)" }} // 粒子消散平替
                  whileHover={{ y: -5, scale: 1.05 }}
                  className="relative group flex items-center gap-3 px-4 py-2 rounded-full bg-neutral-800/40 border border-neutral-700/50 backdrop-blur-md shadow-lg"
                >
                  {/* 音乐胶囊/气泡，如果有提取色可以用动态style，这里用CSS渐变占位 */}
                  <div className="w-6 h-6 rounded-full bg-gradient-to-tr from-indigo-500/40 to-purple-500/40 shadow-inner flex-shrink-0" />
                  <span className="text-sm text-neutral-300 font-light truncate max-w-[120px]">
                    {track.title}
                  </span>

                  {/* 移出按钮 */}
                  <button
                    onClick={() => handleRemove(track.id)}
                    className="absolute -top-2 -right-2 w-6 h-6 bg-red-500/80 rounded-full text-white flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity backdrop-blur-sm"
                    title="移出曲库"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </motion.div>
              ))}

              {libraryTracks.length === 0 && (
                <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="w-full h-full flex flex-col items-center justify-center text-neutral-600">
                  <Disc3 className="w-12 h-12 mb-4 opacity-20" />
                  <p className="text-sm tracking-widest">罐子里空空如也</p>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
        </div>
      </div>
    </div>
  );
}
