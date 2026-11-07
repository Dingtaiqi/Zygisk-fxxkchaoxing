            $('.slidescroll').hide();
            $('.slidescroll').eq(__INDEX__).show().css('height', '100%');
            $('.readListNav .swiper-slide span').removeClass('on');
            $('.readListNav .swiper-slide').eq(__INDEX__).find('span').addClass('on');
            $('.readListNav .swiper-slide').eq(__INDEX__).trigger('tap');
