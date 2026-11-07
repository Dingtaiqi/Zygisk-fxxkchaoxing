(function() {
    var answers = __RCANSWERSJSON__;
    var filled = 0;
    var qid = (document.querySelector('input[name=questionId]')||{}).value || '';
    // 新格式：swiper slides（hide/show机制）
    var slides = document.querySelectorAll('div.swiper-slide.slidescroll');
    if (slides.length > 0) {
        for (var i = 0; i < answers.length && i < slides.length; i++) {
            // jQuery切换slide
            $('.slidescroll').hide();
            $('.slidescroll').eq(i).show().css('height', '100%');
            $('.readListNav .swiper-slide span').removeClass('on');
            $('.readListNav .swiper-slide').eq(i).find('span').addClass('on');
            $('.readListNav .swiper-slide').eq(i).trigger('tap');
            var slide = slides[i];
            var ans = answers[i];
            var singleOpts = slide.querySelectorAll('div.child-singleChoice');
            var multiOpts = slide.querySelectorAll('div.child-mulChoice');
            var judgeOpts = slide.querySelectorAll('div.child-trueOrFalse');
            var editor = slide.querySelector('div.editorItem, div.jdt');
            var ta = slide.querySelector('textarea');
            if (singleOpts.length > 0 || (slide.querySelector('div.answerList.radioList') && !slide.querySelector('div.clozeTextNew'))) {
                var opts = singleOpts.length > 0 ? singleOpts : slide.querySelectorAll('div.answerList.radioList');
                var idx = parseInt(ans) - 1;
                if (!isNaN(idx) && idx >= 0 && idx < opts.length) {
                    for (var k = 0; k < opts.length; k++) { opts[k].classList.remove('on'); }
                    opts[idx].classList.add('on');
                    $(opts[idx]).trigger('tap');
                    filled++;
                }
            } else if (multiOpts.length > 0) {
                var indices = [];
                var ansStr = String(ans);
                if (ansStr.indexOf('[') >= 0) { try { indices = JSON.parse(ansStr); } catch(e) {} }
                else if (ansStr.indexOf(',') >= 0) { indices = ansStr.split(',').map(function(v){return parseInt(v);}); }
                else { var n = parseInt(ans); if (!isNaN(n)) indices = [n]; }
                for (var k = 0; k < indices.length; k++) {
                    var mi = parseInt(indices[k]) - 1;
                    if (mi >= 0 && mi < multiOpts.length) {
                        // 多选tap处理器会toggle on类，不要预先设置
                        if (!multiOpts[mi].classList.contains('on')) {
                            $(multiOpts[mi]).trigger('tap');
                        }
                        filled++;
                    }
                }
            } else if (judgeOpts.length > 0) {
                var jidx = (String(ans) === '1' || String(ans) === '1.0' || String(ans).toLowerCase() === 'true' || String(ans) === '对') ? 0 : 1;
                if (jidx < judgeOpts.length) {
                    for (var k = 0; k < judgeOpts.length; k++) { judgeOpts[k].classList.remove('on'); }
                    judgeOpts[jidx].classList.add('on');
                    $(judgeOpts[jidx]).trigger('tap');
                    filled++;
                }
            } else if (editor || ta) {
                var content = String(ans).replace(/^"|"$/g, '').replace(/^\[|\]$/g, '');
                // 填textarea
                if (ta) {
                    ta.value = content;
                    ta.dispatchEvent(new Event('input', {bubbles:true}));
                }
                // 通过data-editorIndex找到当前slide的UEditor并设置内容
                // （process_2/process_4也是这样读的：editors[editorIndex].getContent()）
                var edItem = slide.querySelector('.editorItem');
                if (edItem) {
                    var edIdx = parseInt(edItem.getAttribute('data-editorIndex'));
                    if (!isNaN(edIdx) && window.editors && window.editors[edIdx]) {
                        try {
                            var ed = window.editors[edIdx];
                            if (ed.setContent) ed.setContent(content);
                            else if (ed.ueditor) ed.ueditor.setContent(content);
                        } catch(ex) {}
                    }
                }
                filled++;
            }
            // 每答完一个子题就保存
            if (qid && typeof readComprehensionSetAnswer === 'function') {
                readComprehensionSetAnswer(qid);
            }
        }
    } else {
        // 旧格式：ul.answerList
        var answerLists = document.querySelectorAll('ul.answerList');
        for (var i = 0; i < answers.length && i < answerLists.length; i++) {
            var targetIdx = parseInt(answers[i]) - 1;
            if (isNaN(targetIdx) || targetIdx < 0) continue;
            var options = answerLists[i].querySelectorAll('li.clearfix.single.workWrap, div.singleChoice, label.option-item');
            if (options.length > targetIdx) {
                options[targetIdx].click(); filled++;
            }
        }
    }
    return '阅读理解已填写: ' + filled + '/' + answers.length + ' 个子题';
})();