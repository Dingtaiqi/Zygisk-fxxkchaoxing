(function() {
    var answers = __CLOZEANSWERSJSON__;
    var filled = 0;
    // 新格式：clozeTextNewQuesItem（hide/show swiper）
    var newSlides = document.querySelectorAll('div.clozeTextNewQuesItem');
    if (newSlides.length > 0) {
        var allSlides = document.querySelectorAll('div.swiper-slide.slidescroll');
        var navSlides = document.querySelectorAll('.readListNav .swiper-slide');
        for (var i = 0; i < answers.length && i < newSlides.length; i++) {
            // 切换swiper slide
            for (var s = 0; s < allSlides.length; s++) { allSlides[s].style.display = 'none'; }
            if (i < allSlides.length) { allSlides[i].style.display = ''; allSlides[i].style.height = '100%'; }
            if (navSlides.length > i) {
                for (var n = 0; n < navSlides.length; n++) { navSlides[n].querySelector('span').classList.remove('on'); }
                if (navSlides[i].querySelector('span')) navSlides[i].querySelector('span').classList.add('on');
                $(navSlides[i]).trigger('tap');
            }
            var targetIdx = parseInt(answers[i]);
            if (isNaN(targetIdx) || targetIdx < 1) continue;
            var options = newSlides[i].querySelectorAll('div.clozeTextNew.answerList.radioList');
            if (targetIdx > 0 && targetIdx <= options.length) {
                options[targetIdx - 1].classList.add('on');
                $(options[targetIdx - 1]).trigger('tap'); filled++;
            }
        }
    } else {
        // 旧格式：fillinBlanksChooseName
        var slides = document.querySelectorAll('div.swiper-slide.fillinBlanksChooseName');
        for (var i = 0; i < answers.length && i < slides.length; i++) {
            var targetIdx = parseInt(answers[i]);
            if (isNaN(targetIdx) || targetIdx < 1) continue;
            var options = slides[i].querySelectorAll('div.answerList.radioList.fillinBlanksChoose');
            if (targetIdx > 0 && targetIdx <= options.length) {
                $(options[targetIdx - 1]).trigger('tap'); filled++;
            }
        }
    }
    // 备选方案
    if (filled === 0) {
        var allSlides = document.querySelectorAll('div.swiper-slide.fillinBlanksChooseName');
        if (allSlides.length === 0) allSlides = document.querySelectorAll('div.clozeTextNewQuesItem');
        for (var i = 0; i < answers.length && i < allSlides.length; i++) {
            var targetIdx = parseInt(answers[i]);
            if (isNaN(targetIdx) || targetIdx < 1) continue;
            var opts = allSlides[i].querySelectorAll('div.answerList.radioList:not(.clozeTextNew), div.clozeTextNew.answerList.radioList');
            if (opts.length === 0) opts = allSlides[i].querySelectorAll('div.fillinBlanksChoose, div.radioList');
            if (targetIdx > 0 && targetIdx <= opts.length) {
                $(opts[targetIdx - 1]).trigger('tap'); filled++;
            }
        }
    }
    return '完形填空已填写: ' + filled + '/' + answers.length + ' 个空';
})();