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
                    hidden.value = targetIdx === 0 ? 'true' : 'false';
                    hidden.dispatchEvent(new Event('change', {bubbles:true}));
                }
                li.click();
                return '章节测验判断已选' + (targetIdx + 1);
            }
        }
        return '章节测验未找到判断';
    } else if (isExamMode) {
        var options = document.querySelectorAll('.judgeoption');
        if (options.length > targetIdx) {
            var targetOption = options[targetIdx];
            for (var i = 0; i < options.length; i++) {
                options[i].classList.remove('on');
            }
            targetOption.classList.add('on');
            var questionWrap = targetOption.closest('.questionWrap');
            var hiddenInput = questionWrap ? questionWrap.querySelector('input[name^="answer"]:not([name^="answers"])') : null;
            if (hiddenInput) {
                hiddenInput.value = targetIdx === 0 ? 'true' : 'false';
            }
            var touchEndEvent = new TouchEvent('touchend', {bubbles: true, cancelable: true, touches: [new Touch({identifier: 0, target: targetOption})]});
            targetOption.dispatchEvent(touchEndEvent);
            targetOption.click();
            return '考试判断题已选第' + targetIdx + '个选项';
        }
        return '考试未找到判断题选项';
    } else if (isQuizMode) {
        var quizList = vm.quizList;
        if (quizList && quizList.length > questionIndex) {
            quizList[questionIndex].personAnswer.myoption = targetIdx === 0 ? '1' : '2';
            var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
            if (questionContainers.length > questionIndex) {
                var questionContainer = questionContainers[questionIndex];
                var options = questionContainer.querySelectorAll('label.option-item');
                if (options.length > targetIdx) {
                    options[targetIdx].click();
                }
            }
            return '随堂判断题已选第' + targetIdx + '个选项';
        }
        return '随堂模式未找到判断题';
    } else if (isPublicCourseMode) {
        var lis = document.querySelectorAll('ul.answerList li');
        if (lis.length > targetIdx) {
            lis[targetIdx].click();
            return '公网课程判断题已选第' + (targetIdx + 1) + '个选项';
        }
        return '公网课程未找到选项';
    } else {
        var tfKey = String.fromCharCode(65 + targetIdx);
        var clicked = false;
        document.querySelectorAll('.Answer').forEach(function(el) {
            var ori = el.querySelector('[orichoice]');
            if (ori && ori.getAttribute('orichoice') === tfKey) {
                el.click(); clicked = true;
            }
            var chk = el.querySelector('.check');
            if (!clicked && chk && chk.textContent.trim() === tfKey) {
                el.click(); clicked = true;
            }
        });
        return clicked ? '作业判断题已选key=' + tfKey : '作业判断题未找到key=' + tfKey;
    }
})();