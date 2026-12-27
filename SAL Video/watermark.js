(() => {
  document.querySelectorAll('.video-watermark').forEach(mark => {
    const video = document.getElementById(mark.dataset.videoId);
    if (!video) return;
    const update = () => {
      const duration = video.duration;
      const visible = !video.hidden && !video.ended && video.readyState >= 1;
      let start = 0;
      if (mark.dataset.mode === 'end') {
        start = Number.isFinite(duration) ? Math.max(0, duration - 15) : Infinity;
      } else if (mark.dataset.mode === 'custom') {
        start = Number(mark.dataset.start);
      }
      mark.hidden = !visible || video.currentTime < start;
    };
    ['loadedmetadata', 'durationchange', 'timeupdate', 'seeking', 'seeked', 'ended', 'emptied', 'error'].forEach(event => video.addEventListener(event, update));
    new MutationObserver(update).observe(video, { attributes: true, attributeFilter: ['hidden'] });
    update();
  });
  document.querySelectorAll('.watermark-fullscreen').forEach(button => {
    if (!document.fullscreenEnabled || !button.parentElement.requestFullscreen) return;
    const video = button.parentElement.querySelector('video');
    if (video && video.controlsList) video.controlsList.add('nofullscreen');
    button.hidden = false;
    button.addEventListener('click', async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await button.parentElement.requestFullscreen();
      } catch (error) {
        button.textContent = 'Vollbild nicht verfügbar';
      }
    });
  });
})();
