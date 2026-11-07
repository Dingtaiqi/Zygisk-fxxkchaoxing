(function() {
    var answers = __SUBANSWERSJSON__;
    var slides = document.querySelectorAll('div.swiper-slide.slidescroll');
    var navSlides = document.querySelectorAll('.readListNav .swiper-slide');
    var filled = 0;
    for (var i = 0; i < answers.length && i < slides.length; i++) {
        // 先切换swiper slide（通过显示/隐藏实现，swiperaction.js中的逻辑）
        for (var s = 0; s < slides.length; s++) { slides[s].style.display = 'none'; }
        if (i < slides.length) slides[i].style.display = '';
        slides[i].style.height = '100%';
        // 更新nav标签状态
        if (navSlides.length > i) {
            for (var n = 0; n < navSlides.length; n++) {
                navSlides[n].querySelector('span').classList.remove('on');
            }
            if (navSlides[i].querySelector('span')) navSlides[i].querySelector('span').classList.add('on');
        }
        // 与用户实际点击一样，也触发tap给页面监听器
        if (navSlides.length > i) $(navSlides[i]).trigger('tap');
        var slide = slides[i];
        var ans = answers[i];
        var targetIdx = parseInt(ans) - 1;
        if (isNaN(targetIdx) || targetIdx < 0) continue;
        // 共用选项题：span[choice_name]
        var choiceSpans = slide.querySelectorAll('span[class*="choice"]');
        if (choiceSpans.length > 0) {
            var targetLetter = String.fromCharCode(65 + targetIdx);
            for (var j = 0; j < choiceSpans.length; j++) {
                if (choiceSpans[j].getAttribute('choice_name') === targetLetter) {
                    for (var k = 0; k < choiceSpans.length; k++) { choiceSpans[k].classList.remove('on'); }
                    choiceSpans[j].classList.add('on');
                    $(choiceSpans[j]).trigger('tap');
                    if (typeof fireAnswerChangeEvent === 'function') fireAnswerChangeEvent(choiceSpans[j]);
                    filled++; break;
                }
            }
        } else {
            // 听力题：child-singleChoice 或 answerList.radioList
            var options = slide.querySelectorAll('div.child-singleChoice');
            if (options.length === 0) options = slide.querySelectorAll('div.answerList.radioList:not(.clozeTextNew)');
            if (options.length > targetIdx) {
                options[targetIdx].classList.add('on');
                $(options[targetIdx]).trigger('tap');
                if (typeof fireAnswerChangeEvent === 'function') fireAnswerChangeEvent(options[targetIdx]);
                filled++;
            }
        }
    }
    return '已填写 ' + filled + '/' + answers.length + ' 个子题';
})();