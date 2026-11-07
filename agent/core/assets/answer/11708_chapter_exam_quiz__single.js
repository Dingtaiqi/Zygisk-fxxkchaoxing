(function() {
    var targetIndices = __INDICESJSON__;
    var questionIndex = __CURRENTQUESTIONINDEX__;
    var findChapterTestContainers = function() {
        var ct = document.querySelectorAll('div.Py-mian1.singleQuesId');
        if (ct.length > 0) return ct;
        var iframes = document.querySelectorAll('iframe');
        for (var i = 0; i < iframes.length; i++) {
            try {
                var doc = iframes[i].contentDocument || iframes[i].contentWindow.document;
                if (!doc) continue;
                ct = doc.querySelectorAll('div.Py-mian1.singleQuesId');
                if (ct.length > 0) return ct;
                var innerIframes = doc.querySelectorAll('iframe');
                for (var j = 0; j < innerIframes.length; j++) {
                    try {
                        var innerDoc = innerIframes[j].contentDocument || innerIframes[j].contentWindow.document;
                        if (!innerDoc) continue;
                        ct = innerDoc.querySelectorAll('div.Py-mian1.singleQuesId');
                        if (ct.length > 0) return ct;
                    } catch(e3) {}
                }
            } catch(e2) {}
        }
        return null;
    };
    var ctContainers = findChapterTestContainers();
    var isChapterTest = ctContainers !== null;
    var isExamMode = document.querySelector('div.ans-cc-exam') !== null;
    var isQuizMode = document.querySelector('form.answer-box') !== null;
    if (isChapterTest) {
        if (ctContainers.length > questionIndex) {
            var container = ctContainers[questionIndex];
            var lis = container.querySelectorAll('ul.answerList li');
            var qid = container.getAttribute('data');
            var names = '';
            for (var i = 0; i < targetIndices.length; i++) {
                var idx = targetIndices[i] - 1;
                if (idx >= 0 && idx < lis.length) {
                    var li = lis[idx];
                    li.classList.add('cur');
                    var em = li.querySelector('em.choose-opt');
                    if (em) names += em.textContent.trim();
                    li.click();
                }
            }
            var hidden = document.getElementById('answers' + qid);
            if (hidden) {
                hidden.value = names;
                hidden.dispatchEvent(new Event('change', {bubbles:true}));
            }
            return '章节测验多选已选' + targetIndices.length + '个';
        }
        return '章节测验未找到多选';
    } else if (isExamMode) {
        var $options = $('.mulChoice');
        var questionId = document.querySelector('input[name="questionId"]').value;
        var $hiddenInput = $('#answers' + questionId);
        $options.removeClass('on');
        function simulateTap(el) {
            try {
                var r = el.getBoundingClientRect();
                var cx = r.left + r.width / 2;
                var cy = r.top + r.height / 2;
                var t = new Touch({
                    identifier: Date.now(),
                    target: el,
                    clientX: cx, clientY: cy,
                    screenX: cx, screenY: cy,
                    pageX: cx, pageY: cy,
                    radiusX: 1, radiusY: 1,
                    rotationAngle: 0, force: 1
                });
                var tsOpts = {bubbles:true, cancelable:true, touches:[t], targetTouches:[t], changedTouches:[t]};
                el.dispatchEvent(new TouchEvent('touchstart', tsOpts));
                var teOpts = {bubbles:true, cancelable:true, touches:[], targetTouches:[], changedTouches:[t]};
                el.dispatchEvent(new TouchEvent('touchend', teOpts));
            } catch(e) {
                $(el).addClass('on');
            }
        }
        for (var i = 0; i < targetIndices.length; i++) {
            var idx = targetIndices[i] - 1;
            if (idx >= 0 && idx < $options.length) {
                simulateTap($options[idx]);
            }
        }
        var selectedNames = '';
        $options.filter('.on').each(function() {
            selectedNames += $(this).attr('name') || '';
        });
        selectedNames = selectedNames.split('').sort().join('');
        if ($hiddenInput.length > 0) {
            $hiddenInput[0].value = selectedNames;
        }
        return '考试多选题已选' + targetIndices.length + '个选项';
    } else if (isQuizMode) {
        var quizList = vm.quizList;
        if (quizList && quizList.length > questionIndex) {
            var letters = '';
            for (var i = 0; i < targetIndices.length; i++) {
                letters += String.fromCharCode(64 + targetIndices[i]);
            }
            quizList[questionIndex].personAnswer.myoption = letters;
            var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
            if (questionContainers.length > questionIndex) {
                var questionContainer = questionContainers[questionIndex];
                var checkboxes = questionContainer.querySelectorAll('input[type="checkbox"]');
                for (var i = 0; i < targetIndices.length; i++) {
                    var idx = targetIndices[i] - 1;
                    if (idx >= 0 && idx < checkboxes.length) {
                        checkboxes[idx].checked = true;
                        checkboxes[idx].dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }
            }
            return '随堂多选题已选' + targetIndices.length + '个选项';
        }
        return '随堂模式未找到多选题';
    } else {
        var $options = $('.Answer');
        var hasOrichoice = $options.first().find('[orichoice]').attr('orichoice') !== undefined;
        var names = '';
        for (var i = 0; i < targetIndices.length; i++) {
            if (hasOrichoice) {
                var targetKey = String.fromCharCode(64 + targetIndices[i]);
                var $o = null;
                $options.each(function() {
                    if ($(this).find('[orichoice]').attr('orichoice') === targetKey) {
                        $o = $(this); return false;
                    }
                });
                if ($o && $o.length > 0) {
                    $o.click();
                    var n = $o.find('[orichoice]').attr('orichoice');
                    if (n) names += n;
                }
            } else {
                var idx = targetIndices[i] - 1;
                if (idx >= 0 && idx < $options.length) {
                    var $o = $options.eq(idx);
                    $o.click();
                }
            }
        }
        if (names) {
            var $hf = $('.pad30').find('input[type="hidden"]').filter(function(){ return /^answers?\d+$/.test(this.name); }).first();
            if ($hf.length > 0) $hf.val(names).trigger('change');
        }
        return '作业多选题已选' + targetIndices.length + '个';
    }
})();