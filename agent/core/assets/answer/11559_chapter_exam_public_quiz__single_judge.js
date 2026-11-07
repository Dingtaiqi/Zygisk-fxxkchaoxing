(function() {
    var targetIdx = __SELECTEDINDEX__ - 1;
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
    var isPublicCourseMode = document.querySelector('form#submitTest ul.answerList') !== null;
    if (isChapterTest) {
        if (ctContainers.length > questionIndex) {
            var container = ctContainers[questionIndex];
            var lis = container.querySelectorAll('ul.answerList li');
            if (lis.length > targetIdx) {
                var li = lis[targetIdx];
                var qid = container.getAttribute('data');
                lis.forEach(function(l) { l.classList.remove('cur'); });
                li.classList.add('cur');
                var hidden = document.getElementById('answer' + qid);
                if (hidden) {
                    var em = li.querySelector('em.choose-opt');
                    hidden.value = em ? em.textContent.trim() : String.fromCharCode(65 + targetIdx);
                    hidden.dispatchEvent(new Event('change', {bubbles:true}));
                }
                li.click();
                return '章节测验单选已选' + (targetIdx + 1);
            }
        }
        return '章节测验未找到选项';
    } else if (isExamMode) {
        var $options = $('.questionWrap .singleoption');
        if ($options.length === 0) $options = $('.judgeoption');
        if ($options.length > targetIdx) {
            var $option = $options.eq(targetIdx);
            $option.addClass('on').siblings().removeClass('on');
            var questionWrap = $option.closest('.questionWrap');
            var questionId = questionWrap.find('input[name^="type"][name$="type"]').val();
            if (!questionId) questionId = questionWrap.find('input[name="questionId"]').val();
            if (questionId) {
                var letter = $option.attr('name') || String.fromCharCode(65 + targetIdx);
                var $hiddenField = $('#answer' + questionId);
                if ($hiddenField.length > 0) $hiddenField.val(letter);
            }
            var touchEndEvent = new TouchEvent('touchend', {bubbles: true, cancelable: true, touches: [new Touch({identifier: 0, target: $option[0]})]});
            $option[0].dispatchEvent(touchEndEvent);
            $option[0].click();
            return '考试单选题已选第' + targetIdx + '个选项';
        }
        return '考试未找到选项';
    } else if (isQuizMode) {
        var quizList = vm.quizList;
        if (quizList && quizList.length > questionIndex) {
            var letter = String.fromCharCode(64 + targetIdx);
            quizList[questionIndex].personAnswer.myoption = letter;
            var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
            if (questionContainers.length > questionIndex) {
                var questionContainer = questionContainers[questionIndex];
                var options = questionContainer.querySelectorAll('label.option-item');
                if (options.length > targetIdx) {
                    options[targetIdx].click();
                }
            }
            return '随堂单选题已选第' + targetIdx + '个选项';
        }
        return '随堂模式未找到题目';
    } else if (isPublicCourseMode) {
        var lis = document.querySelectorAll('ul.answerList li');
        if (lis.length > targetIdx) {
            lis[targetIdx].click();
            return '公网课程单选题已选第' + (targetIdx + 1) + '个选项';
        }
        return '公网课程未找到选项';
    } else {
        var targetKey = String.fromCharCode(65 + targetIdx);
        var $opt = null;
        $('.Answer').each(function() {
            var ori = $(this).find('[orichoice]').attr('orichoice');
            if (ori === targetKey) { $opt = $(this); return false; }
            var chk = $(this).find('.check');
            if (chk.length > 0 && chk.text().trim() === targetKey) { $opt = $(this); return false; }
        });
        if ($opt && $opt.length > 0) {
            $opt.click();
            var n = $opt.find('[orichoice]').attr('orichoice') || $opt.find('.check').attr('data');
            if (n) {
                var $hf = $opt.closest('.pad30').find('input[type="hidden"]').filter(function(){ return /^answer\d+$/.test(this.name); }).first();
                if ($hf.length > 0) $hf.val(n);
            }
            return '作业单选题已选key=' + targetKey;
        }
        return '作业未找到选项 key=' + targetKey;
    }
})();